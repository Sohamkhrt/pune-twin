//! Routing over edges (a state is "driving on edge e"), so turn bans between consecutive edges are honoured.

use crate::graph::Graph;
use crate::rng::Rng;
use std::cmp::Reverse;
use std::collections::BinaryHeap;

const NONE: u32 = u32::MAX;

fn cost(g: &Graph, e: usize) -> f32 {
    g.len[e] / g.speed[e]
}

/// Edges leaving the end of `e`: no banned turn, and no U-turn unless the road ends there.
pub fn successors<'a>(g: &'a Graph, e: usize) -> impl Iterator<Item = usize> + 'a {
    let node = g.to[e];
    let range = g.out(node);
    let alone = range.len() == 1;
    range.filter(move |&n| !g.banned.contains(&(e as u32, n as u32)) && (alone || g.to[n] != g.from[e]))
}

/// Travel times (s) from the start of `start` to the end of every edge reachable within `max_s`, with predecessors.
pub fn dijkstra(g: &Graph, start: usize, max_s: f32) -> (Vec<f32>, Vec<u32>) {
    let mut dist = vec![f32::INFINITY; g.n_edges()];
    let mut prev = vec![NONE; g.n_edges()];
    let mut heap = BinaryHeap::new();
    dist[start] = cost(g, start);
    heap.push(Reverse((dist[start].to_bits(), start as u32))); // non-negative floats order like their bits
    while let Some(Reverse((bits, e))) = heap.pop() {
        let d = f32::from_bits(bits);
        if d > dist[e as usize] {
            continue;
        }
        for n in successors(g, e as usize) {
            let nd = d + cost(g, n);
            if nd <= max_s && nd < dist[n] {
                dist[n] = nd;
                prev[n] = e;
                heap.push(Reverse((nd.to_bits(), n as u32)));
            }
        }
    }
    (dist, prev)
}

pub fn path(prev: &[u32], start: usize, end: usize) -> Vec<u32> {
    let mut p = vec![end as u32];
    let mut e = end;
    while e != start {
        e = prev[e] as usize;
        p.push(e as u32);
    }
    p.reverse();
    p
}

/// A random trip that starts on `start` and lasts between `min_s` and `max_s` seconds at free speed.
pub fn random_trip(g: &Graph, rng: &mut Rng, start: usize, min_s: f32, max_s: f32) -> Option<Vec<u32>> {
    let (dist, prev) = dijkstra(g, start, max_s);
    let far: Vec<usize> = (0..dist.len()).filter(|&e| dist[e] >= min_s && dist[e] <= max_s).collect();
    if far.is_empty() {
        return None;
    }
    Some(path(&prev, start, far[rng.below(far.len())]))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::graph::tests::small;

    #[test]
    fn finds_the_straight_way_and_costs_add_up() {
        let g = small(None, false);
        let (d, prev) = dijkstra(&g, 0, 1000.0);
        assert!((d[4] - 30.0).abs() < 1e-4); // edges 0, 1, 4: 3 x 10 s
        assert_eq!(path(&prev, 0, 4), vec![0, 1, 4]);
    }

    #[test]
    fn honours_turn_bans_and_never_u_turns() {
        let g = small(Some((0, 1)), false); // banned: straight on at node 1
        let (d, _) = dijkstra(&g, 0, 1000.0);
        assert!(d[4].is_infinite(), "the only way to edge 4 was the banned turn");
        assert!(d[2].is_finite()); // the side road is still reachable
        assert!(d[3].is_infinite(), "no U-turn back to node 0 at a junction");
        let g = small(None, false);
        let succ: Vec<usize> = successors(&g, 4).collect(); // edge 4 ends at node 3, a dead end with one way out (edge 6)
        assert_eq!(succ, vec![6]);
    }

    #[test]
    fn random_trip_respects_length_window_and_seed() {
        let g = small(None, false);
        let a = random_trip(&g, &mut Rng::new(3), 0, 15.0, 100.0).unwrap();
        let b = random_trip(&g, &mut Rng::new(3), 0, 15.0, 100.0).unwrap();
        assert_eq!(a, b);
        assert_eq!(a[0], 0);
        assert!(random_trip(&g, &mut Rng::new(3), 0, 500.0, 600.0).is_none());
    }
}
