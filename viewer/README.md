# Pune twin viewer (P1)

Three.js viewer for the baked chunks in `data/<area>/bake`. WebGL2, no sim yet.

    cd viewer
    npm install
    npm run dev            # http://127.0.0.1:5173 (pilot area)
    $env:BAKE_DIR="../data/region/bake"; npm run dev    # PowerShell, whole region
    npm test               # vitest
    node tools/shot.mjs "<url>" out.png                  # headless Edge screenshot

Keys: WASD move, drag look, wheel speed, Shift fast, Q/E down/up, G street/fly, R ruler (click two points),
P provenance colours (green measured, amber derived, red guessed or default), Esc clear.
Click a road, building or walkway (ruler off) for its details: ids, lanes, speed, height and where each value came from.
Street lights are placed from the inferred lighting level of each road (about one per 25 m on a fully lit road, finest tier only); they are not surveyed positions.
Start view by URL: `?e=<easting>&n=<northing>&agl=<m above ground>&yaw=<deg>&pitch=<deg>&mode=street&prov=1`.

The dev server binds to 127.0.0.1 and serves only `.chk`, `.json` and `.bin` files from the bake folder.
