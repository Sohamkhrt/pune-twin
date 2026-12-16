//! pune-sim: runs the vehicle model on a baked network and streams it to the viewer over a local WebSocket.
//!
//!   pune-sim --bake ../data/pilot/bake [--port 8787] [--vehicles 2000] [--seed 1]
//!   pune-sim --bake ../data/pilot/bake --warmup 600     # fill the network before the first viewer connects
//!   pune-sim --bake ../data/pilot/bake --bench 7200      # headless: run N steps, print the speed-up over real time
//!
//! The server binds to 127.0.0.1 only and understands only the commands in proto::parse_command.

mod graph;
mod model;
mod proto;
mod ptwc;
mod rng;
mod route;

use std::net::TcpListener;
use std::path::PathBuf;
use std::time::{Duration, Instant};
use tungstenite::{accept, Message};

struct Args {
    bake: PathBuf,
    port: u16,
    vehicles: usize,
    seed: u64,
    bench: Option<u64>,
    warmup_s: f64,
}

fn parse_args() -> Result<Args, String> {
    let mut a = Args { bake: PathBuf::new(), port: 8787, vehicles: 2000, seed: 1, bench: None, warmup_s: 0.0 };
    let mut it = std::env::args().skip(1);
    while let Some(k) = it.next() {
        let mut val = |name: &str| it.next().ok_or(format!("{name} needs a value"));
        match k.as_str() {
            "--bake" => a.bake = PathBuf::from(val("--bake")?),
            "--port" => a.port = val("--port")?.parse().map_err(|_| "bad --port")?,
            "--vehicles" => a.vehicles = val("--vehicles")?.parse().map_err(|_| "bad --vehicles")?,
            "--seed" => a.seed = val("--seed")?.parse().map_err(|_| "bad --seed")?,
            "--warmup" => a.warmup_s = val("--warmup")?.parse().map_err(|_| "bad --warmup")?,
            "--bench" => a.bench = Some(val("--bench")?.parse().map_err(|_| "bad --bench")?),
            other => return Err(format!("unknown argument {other}")),
        }
    }
    if a.bake.as_os_str().is_empty() {
        return Err("usage: pune-sim --bake <data/area/bake> [--port N] [--vehicles N] [--seed N] [--bench STEPS] [--warmup SECONDS]".into());
    }
    Ok(a)
}

fn load(bake: &PathBuf) -> Result<graph::Graph, String> {
    let road = ptwc::Container::parse(&std::fs::read(bake.join("road_graph.bin")).map_err(|e| format!("road_graph.bin: {e}"))?)?;
    let signals = match std::fs::read(bake.join("signals.bin")) {
        Ok(b) => Some(ptwc::Container::parse(&b)?),
        Err(_) => {
            eprintln!("no signals.bin: every junction is unsignalised");
            None
        }
    };
    graph::Graph::load(&road, signals.as_ref())
}

fn run() -> Result<(), String> {
    let args = parse_args()?;
    let g = load(&args.bake)?;
    let signalised = g.signals.edge_ctl.iter().filter(|&&c| c != graph::NO_CONTROL).count();
    println!("{} nodes, {} edges, {} signalised approaches, {} turn bans", g.n_nodes, g.n_edges(), signalised, g.banned.len());
    let mut sim = model::Sim::new(g, model::Params { target: args.vehicles, ..Default::default() }, args.seed);

    if let Some(steps) = args.bench {
        let t0 = Instant::now();
        for _ in 0..steps {
            sim.step();
        }
        let wall = t0.elapsed().as_secs_f64();
        println!(
            "{steps} steps = {:.0} s simulated in {wall:.2} s wall: {:.1}x real time, {} vehicles, spawned {} finished {} refused {}, hash {:016x}",
            sim.time, sim.time / wall, sim.alive(), sim.spawned, sim.finished, sim.refused_spawns, sim.state_hash()
        );
        return Ok(());
    }

    while sim.time < args.warmup_s {
        sim.step(); // start from a populated network instead of an empty one
    }
    let listener = TcpListener::bind(("127.0.0.1", args.port)).map_err(|e| format!("port {}: {e}", args.port))?;
    println!("listening on ws://127.0.0.1:{}", args.port);
    for stream in listener.incoming() {
        let Ok(stream) = stream else { continue };
        let Ok(mut ws) = accept(stream) else { continue };
        println!("viewer connected");
        let _ = ws.get_mut().set_read_timeout(Some(Duration::from_millis(1)));
        if ws.send(Message::binary(proto::hello(&sim))).is_err() {
            continue;
        }
        let (mut playing, mut speed) = (true, 1.0f32);
        let mut last_frame = Instant::now();
        let mut sim_budget = 0.0f64; // simulated seconds we owe
        let mut last = Instant::now();
        'conn: loop {
            match ws.read() {
                Ok(Message::Text(t)) => match proto::parse_command(t.as_str()) {
                    Some(proto::Command::Pause) => playing = false,
                    Some(proto::Command::Play) => playing = true,
                    Some(proto::Command::Speed(x)) => speed = x,
                    None => {}
                },
                Ok(Message::Close(_)) => break 'conn,
                Ok(_) => {}
                Err(tungstenite::Error::Io(e)) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut) => {}
                Err(_) => break 'conn,
            }
            let now = Instant::now();
            if playing {
                sim_budget += (now - last).as_secs_f64() * speed as f64;
            }
            last = now;
            let dt = sim.p.dt as f64;
            let mut steps = 0;
            while sim_budget >= dt && steps < 400 {
                sim.step();
                sim_budget -= dt;
                steps += 1;
            }
            if steps == 400 {
                sim_budget = 0.0; // cannot keep up: drop the backlog instead of spiralling
            }
            if last_frame.elapsed() >= Duration::from_millis(100) {
                last_frame = Instant::now();
                if ws.send(Message::binary(proto::frame(&sim))).is_err() {
                    break 'conn;
                }
            }
            if steps == 0 {
                std::thread::sleep(Duration::from_millis(2));
            }
        }
        println!("viewer disconnected");
    }
    Ok(())
}

fn main() {
    if let Err(e) = run() {
        eprintln!("{e}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Budget from the design: 5,000 vehicles on the pilot at 20x real time or better. Run `cargo test --release`
    /// for the real number; the debug build is only held to real time. Skipped when the pilot has not been baked.
    #[test]
    fn pilot_meets_the_speed_budget() {
        let bake = PathBuf::from("../data/pilot/bake");
        if !bake.join("road_graph.bin").exists() {
            eprintln!("skipped: no pilot bake");
            return;
        }
        let mut sim = model::Sim::new(load(&bake).unwrap(), model::Params { target: 5000, ..Default::default() }, 1);
        let t0 = Instant::now();
        for _ in 0..1200 {
            sim.step();
        }
        let factor = sim.time / t0.elapsed().as_secs_f64();
        let need = if cfg!(debug_assertions) { 1.0 } else { 20.0 };
        assert!(factor >= need, "{factor:.1}x real time, need {need}x");
        assert!(sim.alive() > 1000, "only {} vehicles on the network", sim.alive());
    }
}
