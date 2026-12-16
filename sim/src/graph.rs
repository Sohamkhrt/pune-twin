//! Road graph for the engine: directed CSR from road_graph.bin plus fixed-time signals from signals.bin.

use crate::ptwc::Container;
use std::collections::{HashMap, HashSet};

pub const NO_CONTROL: u32 = u32::MAX;
const DEFAULT_SPEED_KMH: f32 = 30.0; // links without a speed limit (guess, labelled in the viewer)
const MIN_SPEED_KMH: f32 = 5.0;
const MAX_SPEED_MS: f32 = 27.0;

pub struct Phase {
    pub start: f32,
    pub green: f32,
}

#[derive(Default)]
#[allow(dead_code)] // `inferred` is sent to the viewer in a later slice
pub struct Signals {
    pub cycle: Vec<f32>,
    pub inferred: Vec<bool>,
    pub ph_off: Vec<u32>,
    pub phases: Vec<Phase>,
    /// Per edge: controller index (or NO_CONTROL) and a bitmask of that controller's phases that give this edge green.
    pub edge_ctl: Vec<u32>,
    pub edge_mask: Vec<u32>,
}

impl Signals {
    pub fn is_green(&self, edge: usize, t: f64) -> bool {
        let c = self.edge_ctl[edge];
        if c == NO_CONTROL {
            return true;
        }
        let c = c as usize;
        let cycle = self.cycle[c] as f64;
        if cycle <= 0.0 {
            return true;
        }
        let tt = t.rem_euclid(cycle) as f32;
        let (a, b) = (self.ph_off[c] as usize, self.ph_off[c + 1] as usize);
        (a..b).any(|p| self.edge_mask[edge] >> (p - a) & 1 == 1 && tt >= self.phases[p].start && tt < self.phases[p].start + self.phases[p].green)
    }
}

#[allow(dead_code)] // `lanes` scales junction capacity in a later slice
pub struct Graph {
    pub n_nodes: usize,
    pub off: Vec<u32>,
    pub to: Vec<u32>,
    pub from: Vec<u32>,
    pub link: Vec<i64>,
    pub len: Vec<f32>,
    pub speed: Vec<f32>, // free speed, m/s
    pub lanes: Vec<u8>,
    pub banned: HashSet<(u32, u32)>,
    pub signals: Signals,
}

impl Graph {
    pub fn n_edges(&self) -> usize {
        self.to.len()
    }

    pub fn out(&self, node: u32) -> std::ops::Range<usize> {
        self.off[node as usize] as usize..self.off[node as usize + 1] as usize
    }

    pub fn load(road: &Container, signals: Option<&Container>) -> Result<Graph, String> {
        let off = road.u32s("g_off")?;
        let to = road.u32s("g_to")?;
        let link = road.i64s("g_link")?;
        let len = road.f32s("g_len")?;
        let kmh = road.f32s("g_speed")?;
        let lanes = road.u8s("g_lanes")?;
        let n_nodes = off.len().checked_sub(1).ok_or("empty offsets")?;
        let m = to.len();
        if [link.len(), len.len(), kmh.len(), lanes.len()].iter().any(|&l| l != m) {
            return Err("edge arrays differ in length".into());
        }
        if off[0] != 0 || off[n_nodes] as usize != m || off.windows(2).any(|w| w[0] > w[1]) {
            return Err("bad offsets".into());
        }
        if to.iter().any(|&t| t as usize >= n_nodes) {
            return Err("edge points past the last node".into());
        }
        if len.iter().any(|&l| !(l.is_finite() && l > 0.0)) {
            return Err("edge length must be positive".into());
        }
        let mut from = vec![0u32; m];
        for n in 0..n_nodes {
            for e in off[n] as usize..off[n + 1] as usize {
                from[e] = n as u32;
            }
        }
        let speed = kmh
            .iter()
            .map(|&k| ((if k > 0.0 { k } else { DEFAULT_SPEED_KMH }).max(MIN_SPEED_KMH) / 3.6).min(MAX_SPEED_MS))
            .collect();
        let (tf, tt) = (road.u32s("tb_from")?, road.u32s("tb_to")?);
        if tf.len() != tt.len() || tf.iter().chain(tt.iter()).any(|&e| e as usize >= m) {
            return Err("turn ban outside the graph".into());
        }
        let banned = tf.into_iter().zip(tt).collect();
        let mut g = Graph { n_nodes, off, to, from, link, len, speed, lanes, banned, signals: Signals::default() };
        g.signals = match signals {
            Some(c) => g.load_signals(c)?,
            None => Signals { edge_ctl: vec![NO_CONTROL; m], edge_mask: vec![0; m], ..Default::default() },
        };
        Ok(g)
    }

    fn load_signals(&self, c: &Container) -> Result<Signals, String> {
        let cycle = c.f32s("sg_cycle")?;
        let inferred: Vec<bool> = c.u8s("sg_inferred")?.into_iter().map(|b| b != 0).collect();
        let ph_off = c.u32s("sg_ph_off")?;
        let (start, green) = (c.f32s("sg_ph_start")?, c.f32s("sg_ph_green")?);
        let (ap_off, ap_link) = (c.u32s("sg_ap_off")?, c.i64s("sg_ap_link")?);
        let n = cycle.len();
        let n_ph = start.len();
        if inferred.len() != n || ph_off.len() != n + 1 || ph_off[n] as usize != n_ph || green.len() != n_ph
            || ap_off.len() != n_ph + 1 || ap_off[n_ph] as usize != ap_link.len()
            || ph_off.windows(2).any(|w| w[0] > w[1]) || ap_off.windows(2).any(|w| w[0] > w[1])
        {
            return Err("signals.bin is inconsistent".into());
        }
        let by_link: HashMap<i64, usize> = self.link.iter().enumerate().map(|(e, &l)| (l, e)).collect();
        let mut edge_ctl = vec![NO_CONTROL; self.n_edges()];
        let mut edge_mask = vec![0u32; self.n_edges()];
        for ctl in 0..n {
            for p in ph_off[ctl] as usize..ph_off[ctl + 1] as usize {
                if p - ph_off[ctl] as usize >= 32 {
                    return Err("a controller has more than 32 phases".into());
                }
                for &l in &ap_link[ap_off[p] as usize..ap_off[p + 1] as usize] {
                    if let Some(&e) = by_link.get(&l) {
                        if edge_ctl[e] != NO_CONTROL && edge_ctl[e] != ctl as u32 {
                            continue; // an edge belongs to one controller: the first wins
                        }
                        edge_ctl[e] = ctl as u32;
                        edge_mask[e] |= 1 << (p - ph_off[ctl] as usize);
                    }
                }
            }
        }
        let phases = start.iter().zip(&green).map(|(&s, &g)| Phase { start: s, green: g }).collect();
        Ok(Signals { cycle, inferred, ph_off, phases, edge_ctl, edge_mask })
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use crate::ptwc::tests::{f32b, i64b, pack, u32b};

    /// A straight road 0 -> 1 -> 2 -> 3 (edges 0, 1, 2 each 100 m at 36 km/h), plus a side road 1 -> 4 (edge 3)
    /// and the opposite direction 3 -> 2 -> 1 -> 0 (edges 4, 5, 6). Edge ids follow CSR order by from-node:
    /// node0: e0(0->1)  node1: e1(1->2), e2(1->4), e3(1->0)  node2: e4(2->3), e5(2->1)  node3: e6(3->2)  node4: none.
    pub fn small(ban: Option<(u32, u32)>, with_signal: bool) -> Graph {
        let to = [1u32, 2, 4, 0, 3, 1, 2];
        let off = [0u32, 1, 4, 6, 7, 7];
        let link = [100i64, 101, 102, 103, 104, 105, 106];
        let (tf, tt): (Vec<u32>, Vec<u32>) = ban.into_iter().unzip();
        let road = pack(&[
            ("g_off", "u32", u32b(&off), off.len()),
            ("g_to", "u32", u32b(&to), to.len()),
            ("g_link", "i64", i64b(&link), link.len()),
            ("g_len", "f32", f32b(&[100.0; 7]), 7),
            ("g_speed", "f32", f32b(&[36.0; 7]), 7),
            ("g_lanes", "u8", vec![1; 7], 7),
            ("tb_from", "u32", u32b(&tf), tf.len()),
            ("tb_to", "u32", u32b(&tt), tt.len()),
        ]);
        let sig = pack(&[
            ("sg_cycle", "f32", f32b(&[60.0]), 1),
            ("sg_inferred", "u8", vec![0], 1),
            ("sg_ph_off", "u32", u32b(&[0, 2]), 2),
            ("sg_ph_start", "f32", f32b(&[0.0, 30.0]), 2),
            ("sg_ph_green", "f32", f32b(&[25.0, 25.0]), 2),
            ("sg_ap_off", "u32", u32b(&[0, 1, 2]), 3),
            ("sg_ap_link", "i64", i64b(&[100, 105]), 2), // phase 0 serves link 100 (edge 0 into node 1), phase 1 link 105
        ]);
        let c = Container::parse(&road).unwrap();
        let s = Container::parse(&sig).unwrap();
        Graph::load(&c, if with_signal { Some(&s) } else { None }).unwrap()
    }

    #[test]
    fn loads_and_maps_signals_to_edges() {
        let g = small(Some((0, 2)), true);
        assert_eq!((g.n_nodes, g.n_edges()), (5, 7));
        assert_eq!(g.from, vec![0, 1, 1, 1, 2, 2, 3]);
        assert!(g.banned.contains(&(0, 2)));
        assert!((g.speed[0] - 10.0).abs() < 1e-6);
        assert_eq!(g.signals.edge_ctl[0], 0);
        assert_eq!(g.signals.edge_ctl[5], 0);
        assert_eq!(g.signals.edge_ctl[1], NO_CONTROL);
    }

    #[test]
    fn signal_phases_alternate_and_cycle() {
        let g = small(None, true);
        assert!(g.signals.is_green(0, 10.0) && !g.signals.is_green(0, 26.0) && !g.signals.is_green(0, 40.0));
        assert!(g.signals.is_green(5, 40.0) && !g.signals.is_green(5, 10.0));
        assert!(g.signals.is_green(0, 70.0)); // next cycle
        assert!(g.signals.is_green(1, 40.0)); // unsignalised edge is always green
    }

    #[test]
    fn rejects_broken_graphs() {
        let bad = pack(&[
            ("g_off", "u32", u32b(&[0, 5]), 2), ("g_to", "u32", u32b(&[0]), 1), ("g_link", "i64", i64b(&[1]), 1),
            ("g_len", "f32", f32b(&[10.0]), 1), ("g_speed", "f32", f32b(&[30.0]), 1), ("g_lanes", "u8", vec![1], 1),
            ("tb_from", "u32", u32b(&[]), 0), ("tb_to", "u32", u32b(&[]), 0),
        ]);
        assert!(Graph::load(&Container::parse(&bad).unwrap(), None).is_err());
    }
}
