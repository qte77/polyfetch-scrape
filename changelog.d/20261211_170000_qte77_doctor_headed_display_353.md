### Fixed

- `polyfetch doctor --headed` on a host with no display now says the browser is installed
  but a headed launch needs a display (run under `xvfb-run -a` or set `DISPLAY`), and exits
  1. Before, it reported the browser as missing and suggested `doctor --fix`, which would
  reinstall a browser that was already there; `--fix` no longer reinstalls in this case
  (#353).
