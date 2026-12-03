# گنجینه · Ganjineh

Ganjineh is a Persian, right-to-left inventory, sales, and accounting app for a gold shop. It runs on one shop computer with Python 3.12, Django 5.2 LTS, PostgreSQL, Gunicorn and Caddy. Counter computers and phones use a browser on the shop LAN.

## Start the live installation

1. On the always-on shop computer, install Docker Engine with the Compose plugin. Copy `.env.example` to `.env` and restrict its permissions with `chmod 600 .env`.
2. Generate separate values for `POSTGRES_PASSWORD`, `POSTGRES_MIGRATION_PASSWORD`, `POSTGRES_WEB_PASSWORD`, and `DJANGO_SECRET_KEY` with `openssl rand -hex 40`. Set `SHOP_HOST` to the name or private IP staff will use. Set `BIND_ADDRESS` to the shop computer's reserved LAN IP and keep `HTTPS_PORT=443` if available.
3. Start the stack and make the manager's individual login.

   ```sh
   docker compose build app
   ./deploy/migrate.sh
   docker compose run --rm --no-deps migrate python manage.py shop_user manager --manager
   docker compose run --rm --no-deps migrate python manage.py accounting_owner manager
   docker compose up -d --wait
   ```

4. Open the shop HTTPS address after trusting the local certificate. The manager's first screen offers **ساخت اولین دسته**. Add individual accounts under **حسابداری → تنظیمات**. The account owner can assign inventory roles under **تاریخچهٔ تغییرات → نقش‌های فروشگاه**.

On Linux hosts where Docker bridge port publishing is filtered, set `COMPOSE_FILE=compose.yaml:deploy/compose.host-network.yaml` in `.env`. The proxy then listens on `BIND_ADDRESS` and reaches Gunicorn through a shared Unix socket.
The live stack starts with empty categories, pieces, locations and customers. Database, photo and certificate data live in separate Docker volumes. The first image build needs internet access to fetch dependencies. Staff use the LAN for checkout, QR scanning and exports after installation.

## Connect another counter or phone

Use the same LAN or staff Wi-Fi as the shop computer. Reserve its address in the router. If using a DNS name such as `ganjineh.home.arpa`, add a local DNS record pointing to that address. If using an IP, put that IP in `SHOP_HOST` and open the exact same address on each device. Include a custom HTTPS port in the URL when applicable. Keep the HTTPS port within the shop network.

Export the proxy’s public certificate.

```sh
docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt ganjineh-shop-ca.crt
openssl x509 -in ganjineh-shop-ca.crt -noout -fingerprint -sha256
```

Transfer the public certificate to the shop devices and compare its fingerprint with the one shown on the shop computer. On a desktop, add it to the browser or operating system's trusted root authorities. Install it on the phone using the appropriate settings.

- **iPhone and iPad**. Install the downloaded certificate profile. In Settings → General → About → Certificate Trust Settings, enable full trust for the shop root. [Apple instructions](https://support.apple.com/en-ie/102390)
- **Android**. Open Security & privacy → More security settings → Encryption & credentials → Install a certificate and select **CA certificate**. Choose the shop certificate. Menu names vary by phone. [Google certificate instructions](https://support.google.com/pixelphone/answer/2844832)

Visit the shop address and confirm the browser opens it without a certificate warning. Tap **اسکن کد** and grant camera permission. QR labels contain the plain item or location code. A USB scanner in keyboard mode should send Enter after the code. [Browser camera requirements](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia)

## Inventory and sales at the counter

- On **موجودی**, search by code or name. Entering or scanning an exact code opens the piece or location. Filter by category, location, sale status or **نیاز به تکمیل**, then use **خروجی اکسل** to export all matching rows. Use **اکسل و عکس‌ها (ZIP)** on inventory, search results or an individual location to save that workbook with labeled JPEGs such as `photos/NimS0012.jpeg`. Use **دانلود گروهی عکس** to download photos for every matching result as a ZIP, with a choice of raw or labeled JPEGs. The workbook still lists pieces awaiting a photo. If a previously uploaded original is unavailable, the ZIP lists the affected codes in `photo-errors.txt`.
- For **مانکن‌ها و گاوصندوق‌ها**, open a location to see its pieces and display groups, print QR labels or start a count. Scan, type or mark the photographed piece as seen. Reopening a count resumes the snapshot. Close it to save the dated discrepancy report.
- In **ثبت فروش**, scan or enter a piece. Add any linked pieces that the buyer is taking. Complete missing weights and fees, enter the 18k gram rate, review the estimate, enter the agreed total and confirm the buyer. The receipt uses Tehran time and the sales details saved at confirmation.
- Managers can register and edit stock, manage locations and linked pieces, record stocktakes, and perform sales with the applicable accounting permissions. Standard accounts can view the inventory. The manager’s history panel reads the append-only `logs` schema. PostgreSQL records inventory edits and their history in the same transaction, and database backups include the history.

## Separate repeatable demo

```sh
./deploy/demo.sh up
./deploy/demo.sh up two-line 8444
```

The first demo opens at `https://localhost:8443`. Demo projects bind to the shop computer's loopback address and each instance has its own database and photos. Sign in with `manager` and `DemoGanjineh2026!`. For certificate trust, copy the root from the selected demo project using its environment file and project name. For the default demo, run the following command.
On those Linux hosts, run the demo command with `COMPOSE_FILE=compose.yaml:deploy/compose.host-network.yaml` in the environment.

```sh
docker compose --env-file .deploy/demo-default.env --project-name ganjineh-demo-default \
  cp proxy:/data/caddy/pki/authorities/local/root.crt ganjineh-demo-ca.crt
```

1. Search `sabzjack01l` or `SabzjackL01`. The left mannequin shows `NimS0012` and `zj0003` together. Explore the right mannequin and `Safe01` under locations.
2. Start a sale and add only `NimS0012`. Use **عرفان عبدی**, synthetic national ID `0001234567`, time `11:20`, gram rate `8000000` and agreed amount `20500000`. The estimate is `20640000`.
3. Reopen the left mannequin, start a count and scan `zj0003` twice. The chain remains in stock and the count records one observation. Search `nims۰۰۱۲` to open the sold piece and its receipt.
4. In a fresh demo instance, add both linked pieces and confirm a two-line sale. Start another instance with a new name and unused port to repeat either scenario.

## Accounting

### شروع روز اول

۱. از «حسابداری» وارد «ثبت موجودی اول دوره» شوید. وزن کل طلای فیزیکی و آب‌شده را پیش از اولین معامله، همراه با قیمت هر گرم وارد کنید. اگر چند روز قبل را هم وارد می‌کنید، تاریخ شروع و موجودی ابتدای همان روز را بنویسید. مدیر تا پایان روز بعد از راه‌اندازی برای ورود اولیه فرصت دارد و می‌تواند در تنظیمات زودتر آن را تمام کند.

۲. در «ثبت معامله»، خرید از مشتری یا فروش به مشتری را انتخاب کنید. نام و تلفن، وزن طلا، مبلغ واقعی توافق به تومان و وزن خرید یا فروش انجام‌شده در اپ آب‌شده را وارد کنید. عکس جنس و فاکتور را انتخاب کنید. فقط پس از جابه‌جایی پول، تیک تسویه را بزنید. مشتریان و معامله‌های این دفتر مستقل از انبار هستند.

۳. برای پرداخت یا دریافت بعدی از «در انتظار تسویه» روی «ثبت تسویه» بزنید. این دکمه جابه‌جایی واقعی پول را ثبت می‌کند. سود خرید برابر وزن دریافتی منهای وزن فروخته‌شده در اپ است. سود فروش برابر وزن خریده‌شده در اپ منهای وزن تحویلی است. هر گرم هزار سوت است.

۴. «دفتر طلا» سود امروز و دارایی را نشان می‌دهد. با «ثبت قیمت هر گرم» ارزش تومانی را به‌روز کنید. در «معامله‌ها» بازه را انتخاب و «دریافت اکسل» را بزنید. کد هر معامله در اکسل، صفحهٔ عکس‌ها و تاریخچه را باز می‌کند.

هر روز در پایان فردای آن روز به وقت تهران بسته می‌شود. برای اشتباه، مدیر از صفحهٔ همان معامله «ثبت معکوس معامله» را می‌زند. این سند در تاریخ ثبت خود، اثر طلا، سود و ثبت‌های تسویه را خنثی می‌کند. اصل و دلیل اصلاح باقی می‌مانند. برای ثبت درست، معاملهٔ تازه‌ای وارد کنید.

## Backup and restore

Install `age` and mount a second device on the shop computer. Generate a backup identity with `age-keygen -o ganjineh-recovery-key.txt`. Store that private identity in a separate protected location. Set `BACKUP_RECIPIENT` to its public recipient and `BACKUP_MOUNT` to the actual mount point.

```sh
BACKUP_MOUNT=/mnt/ganjineh-second-device \
BACKUP_RECIPIENT=age1your_public_recipient \
./deploy/backup.sh
```

The script checks that the device is mounted, then writes an encrypted, checksummed PostgreSQL and original-photo archive to its `ganjineh` directory. Set the mount, public recipient and absolute repository path in [the cron example](deploy/backup.cron.example), then install the entry under the Linux account that runs Docker. The example runs daily at 02:15.

For a recovery drill, prepare a second environment file with its own Compose project name, shop host, free HTTPS port and credentials. Build the app image, then restore before starting the app in that project.

```sh
docker compose --env-file .env.restore build app
SHOP_ENV=.env.restore ./deploy/restore.sh /path/to/ganjineh-backup.tar.age /path/to/recovery-key.txt
docker compose --env-file .env.restore up -d --wait
```

The restore verifies the archive, requires an empty database and photo volume, and provisions migration and web roles after restoring the dump. For a public Compose override, set `SHOP_COMPOSE_OVERRIDE` for backup, restore, and migration. `deploy/pull-backups.sh` transfers new archives over SSH and decrypts and verifies them on the receiving workstation before saving them. Sign in using a user from the backup. Verify a mannequin photo, a piece record, a customer, a receipt and a stocktake report. A fresh Caddy volume issues a new root certificate, which recovered clients can trust using the certificate procedure above.

## Verification

Run the PostgreSQL integration tests in a disposable Compose project using a test role with `CREATEDB`. Use `docker compose run --no-deps --rm -e BEHIND_HTTPS_PROXY=0 -e POSTGRES_USER=ganjineh_test -e POSTGRES_PASSWORD migrate python manage.py test --noinput` after provisioning that role and exporting its password locally. The suite covers inventory codes under concurrency, one sale per piece, duplicate confirmation, buyer identity, pricing and history, stocktake discrepancies, uploads, code-named ZIP photos and a 520-piece filtered export.

A browser release script uses Chromium and a test camera with a QR code, and blocks requests to anything outside the selected demo origin. Install Playwright in a local development environment alongside the Python dependencies and install its Chromium browser. Use a fresh demo for each run.

```sh
python -m pip install -r requirements.txt playwright
python -m playwright install chromium
python demo/browser_check.py https://localhost:8443 --screenshots docs/screenshots
python demo/browser_check.py https://localhost:8444 --both
python demo/accounting_browser_check.py https://localhost:8455
```

[Empty live installation](docs/screenshots/live-first-run.png) · [Desktop inventory](docs/screenshots/desktop-inventory.png) · [Desktop mannequin](docs/screenshots/desktop-mannequin.png) · [Mobile checkout](docs/screenshots/mobile-checkout.png) · [Mobile receipt](docs/screenshots/mobile-receipt.png) · [Mobile stocktake](docs/screenshots/mobile-stocktake.png)

[Demo photo sources](demo/photos/SOURCES.md)

## Release and recovery

Build the image from the commit approved for release. Keep the current image available by ID and test an encrypted pre-migration snapshot in an isolated project. Stop the live app while migrating, run `deploy/migrate.sh` with the live environment and Compose override, then start the new image. The migration role owns the schema. Gunicorn connects using the web role.

Before activation, the prior application image and the isolated restore of the pre-release database and photos are the rollback point. Preserve any intervening inventory and customer activity for reconciliation before restoring. After activation, stop checkout and accounting writes together by stopping the app. Preserve the current database, originals, and audit history. Restore a verified snapshot into an isolated project, reconcile the movements and any commits after the snapshot, then resume writes only after the balances and evidence agree.
