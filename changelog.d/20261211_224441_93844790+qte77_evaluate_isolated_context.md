### Fixed

- Docs: USING.md, `docs/scripting.md` and AGENT_LEARNINGS.md said page-script globals can't be read through `page.evaluate` on the browser tier. They can: Patchright's `isolated_context=False` runs the call in the page's main world. The docs now show it and say why the isolated default stays the norm.
