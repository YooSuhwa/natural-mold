# Moldy Studio login renderer

The renderer and wardrobe assets come from the Moldy Studio preview at
`docs/preview/moldy.js` and `docs/preview/wardrobe/` in the original Studio files.
The source copy lives in `public/vendor/moldy-studio/` and adds a time-bounded draw mode.
The iframe entry point draws
the login poses and accepts same-origin messages from its parent. The application
sends pose and normalized coordinates only.

The account forms, focus order, responsive layout and image/SVG fallbacks live in
the product. Build the frontend with `NEXT_PUBLIC_MOLDY_LOGIN_3D=true` to enable the
optional renderer. The product retains its current fallback if WebGL fails or the
visitor requests reduced motion.
