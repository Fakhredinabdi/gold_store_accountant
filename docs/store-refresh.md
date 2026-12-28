# Kamand store workspace

The [design file](https://www.figma.com/design/y4sZNzvuuCZIdlvtO9BBov/?node-id=102-242) retains the earlier visual library. [Current-state studies and alternatives](https://www.figma.com/design/y4sZNzvuuCZIdlvtO9BBov/?node-id=101-23) compare a short green balance panel, a search-first directory and a dark balance-first view. The green summary keeps both customer search and the first result in reach on a 390 px phone.

- [Square](https://mobbin.com/screens/d46a7ab4-30f4-479c-895d-d592dfd9a857) places filters next to item search. Keep the existing inventory drawer and reuse the location filter for mannequin checkout.
- [Wealthsimple](https://mobbin.com/screens/446163f7-c112-4def-abaa-04f25010f72e) emphasizes search and names. Put archive and delete controls behind management, with the original confirmation pages.
- [Monzo](https://mobbin.com/screens/6c2bac17-2f8f-468d-bc8f-c77b4cf7ea5b) groups the balance with common actions. Use the full width on phones and a separate summary column beside the customer directory on larger devices.
- [Glovo](https://mobbin.com/screens/370df234-85f2-4557-983c-12db2b0d29b3) keeps the total adjacent to checkout. Retain the review step and persistent mobile amount, with scroll clearance for fields.

## Validation

The Figma graph check reached sale confirmation and expense entry from the accounting overview at widths 390, 768 and 1440. Interaction readback is distinct from presentation playback. The prototype uses example records and only illustrates selected paths.

Local PostgreSQL integration tests passed. Chromium rendered 32 routes at widths 320, 390, 768, 1024 and 1440 without page overflow. At 390, 768 and 1440, Chromium and WebKit exercised club history and management, vault deposit with edit and confirmation, anonymous mannequin coin review and return, mixed photo purchase confirmation, and invalid then corrected expense entry. These were synthetic desktop browser sessions. Physical camera capture, mobile keyboards, assistive technology and staff usability remain unverified.

## Operational scope

Only fully paid Parsian-only sales can omit identity. Purchases use one document rate. Each item can have its own intake details and photo. The agreed weight rounds to the nearest milligram and the posted amount retains the entered tomans. Staged photos expire during subsequent purchase submissions. The expense register is manager-only and independent of gold trading profit. A log exclusion retains the original reversed document and inventory history.
