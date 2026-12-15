# Moldy Studio login renderer

The renderer and wardrobe assets come from the Moldy Studio preview at
`docs/preview/moldy.js` and `docs/preview/wardrobe/` in the original Studio files.
The source copy lives in `public/vendor/moldy-studio/` and adds a time-bounded draw mode.
The iframe entry point draws
the login poses and accepts same-origin messages from its parent. The application
sends pose names, normalized gaze coordinates and a success or failure signal.
It never sends field values or error details.

The account forms, focus order, responsive layout and image/SVG fallbacks live in
the product. The renderer is on by default. Build the frontend with
`NEXT_PUBLIC_MOLDY_LOGIN_3D=false` to disable it. The login canvas requests
`failIfMajorPerformanceCaveat` so that browsers can decline slow software rendering
before the shader competes with keyboard input. If WebGL2 is unavailable or the visitor
requests reduced motion, ordinary sign-in keeps the WebP at rest. Both sign-in paths use the SVG for password protection.
