//! Car-following simulation: one queue per edge, Intelligent Driver Model, fixed-time signals, synthetic trips.
//!
//! Slice 1 limits (all deliberate, see docs/superpowers/specs/2026-12-17-p2-sim-slice1-design.md):
//! one lane per edge whatever the real lane count, no overtaking, no lane changes, no conflict model inside
//! junctions (a vehicle enters the next edge when there is room), no turning curves, uniform random trips.

use crate::graph::Graph;
use crate::rng::Rng;
use crate::route;
use std::collections::VecDeque;

const STOP_LINE_HOLD_M: f32 = 0.01;
const ENTER_CLEARANCE_M: f32 = 1.0; // the rear vehicle of the next edge must have this much space ahead of the entry
const SPAWN_CLEARANCE_M: f32 = 8.0;
const MIN_SPAWN_EDGE_M: f32 = 20.0;
const FREE: f32 = 1.0e9;

#[derive(Clone)]
pub struct Params {
    pub dt: f32,
    pub target: usize,
    pub spawn_per_step: usize,
    pub trip_min_s: f32,
    pub trip_max_s: f32,
}

impl Default for Params {
    fn default() -> Params {
        Params { dt: 0.5, target: 2000, spawn_per_step: 4, trip_min_s: 120.0, trip_max_s: 900.0 }
    }
}

pub struct Vehicle {
    pub id: u32,
    pub edge: u32,
    pub pos: f32,
    pub v: f32,
    pub route: Vec<u32>,
    pub cursor: usize,
    pub len: f32,
    v0_factor: f32,
    headway: f32,
    accel: f32,
    decel: f32,
    min_gap: f32,
}

pub struct Sim {
    pub g: Graph,
    pub p: Params,
    pub time: f64,
    pub vehicles: Vec<Option<Vehicle>>, // slab; the index is the vehicle id
    free: Vec<u32>,
    pub queues: Vec<VecDeque<u32>>, // per edge, most advanced vehicle first
    rng: Rng,
    pub spawned: u64,
    pub finished: u64,
    pub refused_spawns: u64,
    spawn_edges: Vec<u32>,
}

/// Intelligent Driver Model acceleration. `gap` is bumper to bumper (m), `lead_v` the leader's speed.
pub fn idm(v: f32, v0: f32, gap: f32, lead_v: f32, headway: f32, accel: f32, decel: f32, min_gap: f32) -> f32 {
    let free = 1.0 - (v / v0).powi(4);
    if gap >= FREE {
        return (accel * free).max(-9.0);
    }
    let dv = v - lead_v;
    let s_star = min_gap + (v * headway + v * dv / (2.0 * (accel * decel).sqrt())).max(0.0);
    (accel * (free - (s_star / gap.max(0.1)).powi(2))).max(-9.0)
}

impl Sim {
    pub fn new(g: Graph, p: Params, seed: u64) -> Sim {
        let n = g.n_edges();
        let spawn_edges = (0..n as u32).filter(|&e| g.len[e as usize] >= MIN_SPAWN_EDGE_M).collect();
        Sim {
            g, p, time: 0.0, vehicles: vec![], free: vec![], queues: vec![VecDeque::new(); n], rng: Rng::new(seed),
            spawned: 0, finished: 0, refused_spawns: 0, spawn_edges,
        }
    }

    pub fn alive(&self) -> usize {
        self.vehicles.iter().filter(|v| v.is_some()).count()
    }

    fn v(&self, id: u32) -> &Vehicle {
        self.vehicles[id as usize].as_ref().unwrap()
    }

    fn try_spawn(&mut self) -> bool {
        if self.spawn_edges.is_empty() {
            return false;
        }
        let e = self.spawn_edges[self.rng.below(self.spawn_edges.len())] as usize;
        if let Some(&last) = self.queues[e].back() {
            let l = self.v(last);
            if l.pos - l.len < SPAWN_CLEARANCE_M {
                self.refused_spawns += 1;
                return false;
            }
        }
        let Some(route) = route::random_trip(&self.g, &mut self.rng, e, self.p.trip_min_s, self.p.trip_max_s) else {
            self.refused_spawns += 1;
            return false;
        };
        let veh = Vehicle {
            id: 0, edge: e as u32, pos: 0.0, v: 0.0, route, cursor: 0, len: self.rng.range(4.0, 4.8),
            v0_factor: self.rng.range(0.85, 1.1), headway: self.rng.range(1.0, 1.6), accel: self.rng.range(1.0, 2.0),
            decel: 2.0, min_gap: 2.0,
        };
        let id = match self.free.pop() {
            Some(i) => i,
            None => {
                self.vehicles.push(None);
                (self.vehicles.len() - 1) as u32
            }
        };
        self.vehicles[id as usize] = Some(Vehicle { id, ..veh });
        self.queues[e].push_back(id);
        self.spawned += 1;
        true
    }

    /// Gap (m) and speed of whatever the front vehicle of `e` must follow: a red signal, or the rear vehicle of the next edge.
    fn lead_beyond(&self, e: usize, vid: u32) -> (f32, f32) {
        let veh = self.v(vid);
        let to_end = self.g.len[e] - veh.pos;
        let mut gap = FREE;
        let mut lead_v = 0.0;
        if !self.g.signals.is_green(e, self.time) {
            gap = to_end;
        }
        if let Some(&next) = veh.route.get(veh.cursor + 1) {
            if let Some(&rear) = self.queues[next as usize].back() {
                let r = self.v(rear);
                let g2 = to_end + r.pos - r.len;
                if g2 < gap {
                    gap = g2;
                    lead_v = r.v;
                }
            }
        }
        (gap, lead_v)
    }

    pub fn step(&mut self) {
        let dt = self.p.dt;
        for e in 0..self.queues.len() {
            if self.queues[e].is_empty() {
                continue;
            }
            let limit = self.g.speed[e];
            let mut leader: Option<(f32, f32, f32)> = None; // pos, len, v of the vehicle ahead on this edge (already updated)
            for k in 0..self.queues[e].len() {
                let vid = self.queues[e][k];
                let (gap, lead_v) = match leader {
                    Some((lp, ll, lv)) => (lp - ll - self.v(vid).pos, lv),
                    None => self.lead_beyond(e, vid),
                };
                let me = self.vehicles[vid as usize].as_mut().unwrap();
                let a = idm(me.v, limit * me.v0_factor, gap, lead_v, me.headway, me.accel, me.decel, me.min_gap);
                me.v = (me.v + a * dt).max(0.0);
                me.pos += me.v * dt;
                if let Some((lp, ll, _)) = leader {
                    let cap = lp - ll - 0.05; // never overlap the leader
                    if me.pos > cap {
                        me.pos = cap.max(0.0);
                        me.v = me.v.min(lead_v);
                    }
                }
                leader = Some((me.pos, me.len, me.v));
            }
            self.advance_front(e);
        }
        self.time += dt as f64;
        for _ in 0..self.p.spawn_per_step {
            if self.alive() >= self.p.target {
                break;
            }
            self.try_spawn();
        }
    }

    /// Move the front vehicle of `e` onto its next edge, finish it at the end of its trip, or hold it at the stop line.
    fn advance_front(&mut self, e: usize) {
        let Some(&vid) = self.queues[e].front() else { return };
        let end = self.g.len[e];
        let (pos, next) = {
            let v = self.v(vid);
            (v.pos, v.route.get(v.cursor + 1).copied())
        };
        if pos < end {
            return;
        }
        let Some(next) = next else {
            self.queues[e].pop_front();
            self.vehicles[vid as usize] = None;
            self.free.push(vid);
            self.finished += 1;
            return;
        };
        let red = !self.g.signals.is_green(e, self.time);
        let blocked = self.queues[next as usize].back().map_or(false, |&r| {
            let r = self.v(r);
            r.pos - r.len < ENTER_CLEARANCE_M
        });
        let me = self.vehicles[vid as usize].as_mut().unwrap();
        if red || blocked {
            me.pos = end - STOP_LINE_HOLD_M;
            me.v = 0.0;
            return;
        }
        me.pos -= end;
        me.edge = next;
        me.cursor += 1;
        self.queues[e].pop_front();
        self.queues[next as usize].push_back(vid);
    }

    /// FNV-1a over every vehicle's state in id order: equal hashes mean equal runs.
    pub fn state_hash(&self) -> u64 {
        let mut h: u64 = 0xcbf2_9ce4_8422_2325;
        let mut mix = |x: u64| {
            h ^= x;
            h = h.wrapping_mul(0x100_0000_01b3);
        };
        for v in self.vehicles.iter().flatten() {
            mix(v.id as u64);
            mix(v.edge as u64);
            mix(v.pos.to_bits() as u64);
            mix(v.v.to_bits() as u64);
        }
        mix(self.time.to_bits());
        h
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::graph::tests::small;

    fn sim(target: usize, signal: bool, seed: u64) -> Sim {
        Sim::new(small(None, signal), Params { target, trip_min_s: 15.0, trip_max_s: 100.0, ..Params::default() }, seed)
    }

    #[test]
    fn idm_free_road_reaches_speed_limit_and_brakes_for_a_wall() {
        let mut v = 0.0f32;
        for _ in 0..600 {
            v = (v + idm(v, 10.0, FREE, 0.0, 1.2, 1.5, 2.0, 2.0) * 0.5).max(0.0);
        }
        assert!((v - 10.0).abs() < 0.1);
        // approach a standing obstacle 200 m ahead: must stop short of it
        let (mut v, mut x) = (10.0f32, 0.0f32);
        for _ in 0..400 {
            v = (v + idm(v, 10.0, 200.0 - x, 0.0, 1.2, 1.5, 2.0, 2.0) * 0.5).max(0.0);
            x += v * 0.5;
        }
        assert!(v < 0.05 && x < 200.0 && x > 190.0, "stopped at {x}");
    }

    #[test]
    fn followers_never_overlap_and_vehicles_are_conserved() {
        let mut s = sim(40, true, 1);
        for step in 0..4000 {
            s.step();
            for q in &s.queues {
                for w in 0..q.len().saturating_sub(1) {
                    let (a, b) = (s.v(q[w]), s.v(q[w + 1]));
                    assert!(a.pos - a.len >= b.pos - 1e-3, "overlap at step {step}");
                }
            }
            assert_eq!(s.spawned - s.finished, s.alive() as u64);
            let queued: usize = s.queues.iter().map(|q| q.len()).sum();
            assert_eq!(queued, s.alive());
        }
        assert!(s.finished > 0 && s.spawned > 40, "traffic should flow: finished {} spawned {}", s.finished, s.spawned);
    }

    #[test]
    fn nobody_crosses_a_stop_line_on_red() {
        let mut s = sim(60, true, 2);
        let mut crossings = 0;
        for _ in 0..3000 {
            let before: Vec<(u32, u32, usize)> = s.vehicles.iter().flatten().map(|v| (v.id, v.edge, v.cursor)).collect();
            let t = s.time;
            s.step();
            for (id, e, cursor) in before {
                if let Some(v) = s.vehicles[id as usize].as_ref() {
                    if v.cursor == cursor + 1 && v.edge != e { // (ids are reused: a new vehicle has a fresh route)
                        crossings += 1;
                        assert!(s.g.signals.is_green(e as usize, t), "vehicle {id} left edge {e} on red at t={t}");
                    }
                }
            }
        }
        assert!(crossings > 0);
    }

    #[test]
    fn routes_only_use_allowed_turns() {
        let mut s = Sim::new(small(Some((0, 1)), false), Params { target: 30, trip_min_s: 5.0, trip_max_s: 100.0, ..Params::default() }, 4);
        for _ in 0..2000 {
            s.step();
            for v in s.vehicles.iter().flatten() {
                for w in v.route.windows(2) {
                    assert!(!s.g.banned.contains(&(w[0], w[1])));
                }
            }
        }
        assert!(s.spawned > 30);
    }

    #[test]
    fn same_seed_same_run_different_seed_differs() {
        let run = |seed| {
            let mut s = sim(30, true, seed);
            for _ in 0..1500 {
                s.step();
            }
            s.state_hash()
        };
        assert_eq!(run(7), run(7));
        assert_ne!(run(7), run(8));
    }

    #[test]
    fn a_red_light_builds_a_queue_then_releases_it() {
        // Edge 0 is red from t=25 to t=60. One vehicle per cycle is not interesting: fill and watch speeds.
        let mut s = sim(20, true, 3);
        let mut max_stopped = 0;
        for _ in 0..800 {
            s.step();
            let stopped = s.queues[0].iter().filter(|&&id| s.v(id).v < 0.1).count();
            max_stopped = max_stopped.max(stopped);
        }
        assert!(max_stopped >= 1, "red light should hold at least one vehicle");
        assert!(s.finished > 0, "and release them afterwards");
    }
}
