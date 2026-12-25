---
name: history-layers
description: The browser's back button must match what is on the screen
type: project
---

When a layer opens over a page, the record in `history.state` has to say so. When the layer is gone, the record goes too.

**Why:** a stale record once opened a page with nothing on it but the menu.
**How to use it:** open, close, reload, go back, then try the next click.
