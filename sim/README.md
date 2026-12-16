# pune-sim (P2 slice 1)

Rust engine: cars on the baked road graph, Intelligent Driver Model, fixed-time signals, turn bans, synthetic trips.
Design: `docs/superpowers/specs/2026-12-17-p2-sim-slice1-design.md`.

    cd sim
    cargo test --release                       # includes the 20x real-time budget on the pilot (needs data/pilot/bake)
    cargo run --release -- --bake ../data/pilot/bake --vehicles 3000 --warmup 900 --port 8788
    cargo run --release -- --bake ../data/pilot/bake --bench 7200      # headless speed check

Then open the viewer with `?engine=ws://127.0.0.1:8788`; Space pauses, `[` and `]` halve and double the speed.
Listens on 127.0.0.1 only; accepts the text commands `pause`, `play`, `speed <0.25-50>` and nothing else.

Slice 1 limits: one lane per edge, no lane changes or overtaking, no conflict model in junctions, no turning curves,
uniform random trips (no real demand), cars only, no buses or pedestrians. All parameters are unvalidated defaults.
