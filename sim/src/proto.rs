//! Binary messages from the engine to the viewer (little endian).
//!
//! Hello (once per connection): "PTSH", u32 version, u32 n_edges, then per edge i64 link_id, f32 length_m.
//! Frame (every 0.1 s wall time): "PTSF", u32 version, f64 sim_time_s, u32 n, then per vehicle
//!   u32 id, u32 edge, f32 offset_m, f32 speed_mps, f32 length_m, u8 lane, u8 kind, u16 pad  (24 bytes).

use crate::model::Sim;

pub const VERSION: u32 = 1;
pub const VEHICLE_BYTES: usize = 24;

pub fn hello(sim: &Sim) -> Vec<u8> {
    let n = sim.g.n_edges();
    let mut out = Vec::with_capacity(12 + 12 * n);
    out.extend_from_slice(b"PTSH");
    out.extend_from_slice(&VERSION.to_le_bytes());
    out.extend_from_slice(&(n as u32).to_le_bytes());
    for e in 0..n {
        out.extend_from_slice(&sim.g.link[e].to_le_bytes());
        out.extend_from_slice(&sim.g.len[e].to_le_bytes());
    }
    out
}

pub fn frame(sim: &Sim) -> Vec<u8> {
    let alive: Vec<_> = sim.vehicles.iter().flatten().collect();
    let mut out = Vec::with_capacity(20 + VEHICLE_BYTES * alive.len());
    out.extend_from_slice(b"PTSF");
    out.extend_from_slice(&VERSION.to_le_bytes());
    out.extend_from_slice(&sim.time.to_le_bytes());
    out.extend_from_slice(&(alive.len() as u32).to_le_bytes());
    for v in alive {
        out.extend_from_slice(&v.id.to_le_bytes());
        out.extend_from_slice(&v.edge.to_le_bytes());
        out.extend_from_slice(&v.pos.to_le_bytes());
        out.extend_from_slice(&v.v.to_le_bytes());
        out.extend_from_slice(&v.len.to_le_bytes());
        out.extend_from_slice(&[0u8, 0u8, 0, 0]); // lane, kind, pad
    }
    out
}

/// Viewer commands are plain text lines: "pause", "play", "speed <x>" (0.25 to 50). Anything else is ignored.
#[derive(Debug, PartialEq)]
pub enum Command {
    Pause,
    Play,
    Speed(f32),
}

pub fn parse_command(s: &str) -> Option<Command> {
    let mut it = s.split_whitespace();
    match (it.next()?, it.next(), it.next()) {
        ("pause", None, _) => Some(Command::Pause),
        ("play", None, _) => Some(Command::Play),
        ("speed", Some(x), None) => x.parse::<f32>().ok().filter(|v| (0.25..=50.0).contains(v)).map(Command::Speed),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::graph::tests::small;
    use crate::model::Params;

    #[test]
    fn frame_layout_is_what_the_viewer_reads() {
        let mut s = Sim::new(small(None, false), Params { target: 5, trip_min_s: 15.0, trip_max_s: 100.0, ..Params::default() }, 1);
        for _ in 0..40 {
            s.step();
        }
        let f = frame(&s);
        let n = u32::from_le_bytes(f[16..20].try_into().unwrap()) as usize;
        assert_eq!(&f[0..4], b"PTSF");
        assert_eq!(f.len(), 20 + VEHICLE_BYTES * n);
        assert_eq!(n, s.alive());
        assert!(n > 0);
        assert_eq!(f64::from_le_bytes(f[8..16].try_into().unwrap()), s.time);
        let first = s.vehicles.iter().flatten().next().unwrap();
        assert_eq!(u32::from_le_bytes(f[20..24].try_into().unwrap()), first.id);
        assert_eq!(u32::from_le_bytes(f[24..28].try_into().unwrap()), first.edge);
        let h = hello(&s);
        assert_eq!(h.len(), 12 + 12 * s.g.n_edges());
        assert_eq!(i64::from_le_bytes(h[12..20].try_into().unwrap()), 100);
    }

    #[test]
    fn commands_are_strict() {
        assert_eq!(parse_command("pause"), Some(Command::Pause));
        assert_eq!(parse_command("play"), Some(Command::Play));
        assert_eq!(parse_command("speed 4"), Some(Command::Speed(4.0)));
        for bad in ["", "speed", "speed 0", "speed 99", "speed x", "speed 2 3", "pause now", "quit", "SPEED 2"] {
            assert_eq!(parse_command(bad), None, "{bad:?}");
        }
    }
}
