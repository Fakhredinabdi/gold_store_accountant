# نگین · Kamand Store

[Design library and linked frames](https://www.figma.com/design/y4sZNzvuuCZIdlvtO9BBov/?node-id=112-23) · [Earlier explorations](https://www.figma.com/design/y4sZNzvuuCZIdlvtO9BBov/?node-id=107-23)

The login and section chooser share an arched jewelry display, with a photograph on velvet and fine brass engraving. Original ring and bullion artwork is decorative. Actual stock photos remain separate. Keep photography off transaction inputs and reserve the strongest gold contrast for the current destination or next action.

- [Astra Blingg](https://wpastra.com/templates/blingg-jewelry-store-04/) and the [Touchline sign-in](https://kamand.online/) were references for product-specific photography. The centered arch and jade work surface are specific to Kamand.
- [Fresha](https://mobbin.com/screens/1b9766b2-7257-45b1-ac61-2ff71147c5ac) informed the persistent desktop rail. [KOHO](https://mobbin.com/screens/e49dff2c-e073-421b-8a2f-17458c37f3cd) informed the separation between workspace tabs and contextual actions. Use four destinations on phones, the same links across the top on tablets and a side rail from 1060 px. Stock entry and mannequin shortcuts stay on the inventory page and in the compact menu.
- [Kraken](https://mobbin.com/screens/431a363f-5f4d-44e5-be35-d30a02603678) informed the right-to-left adaptation of aligned values. Keep totals and units legible without using color as their only indicator.
- Prototype starts are [phone](https://www.figma.com/proto/y4sZNzvuuCZIdlvtO9BBov/?node-id=112-46), [tablet](https://www.figma.com/proto/y4sZNzvuuCZIdlvtO9BBov/?node-id=112-432) and [desktop](https://www.figma.com/proto/y4sZNzvuuCZIdlvtO9BBov/?node-id=112-896). Native example screens illustrate selected paths. Graph readback confirmed reachability of sale and expense completion on all three. No human playback study was performed.

## Validation

86 Django tests passed. Local Chromium rendered 32 routes at 320, 390, 768, 1024 and 1440 px without horizontal page overflow. Chromium and WebKit ran 30 workflow cases at 390, 768 and 1440 px with disposable PostgreSQL data and restricted web grants. Cases exercised customer management, deposit review and edit, anonymous mannequin sale review and return, mixed purchase with an uploaded fixture, and invalid then corrected expenses. Additional navigation checks included 320, 375, 601, 740, 761, 820, 1060, 1280 and 1440 px. Simulated sizes do not establish physical keyboard or camera behavior.
