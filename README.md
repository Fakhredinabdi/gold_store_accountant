# گنجینه · Ganjineh

Ganjineh is a Persian, right-to-left inventory and sales app for a gold shop. It runs on one shop computer with Python 3.12, Django 5.2 LTS, PostgreSQL, Gunicorn and Caddy. Counter computers and phones use a browser on the shop LAN.

## Start the live installation

1. On the always-on shop computer, install Docker Engine with the Compose plugin. Copy `.env.example` to `.env` and restrict its permissions with `chmod 600 .env`.
2. Generate separate values for `POSTGRES_PASSWORD` and `DJANGO_SECRET_KEY` with `openssl rand -hex 40`. Set `SHOP_HOST` to the name or private IP staff will use. Set `BIND_ADDRESS` to the shop computer's reserved LAN IP and keep `HTTPS_PORT=443` if available.
3. Start the stack and make the manager's individual login.

   ```sh
   docker compose up -d --build --wait
   docker compose exec app python manage.py shop_user manager --manager
   ```

4. Open the shop HTTPS address after trusting the local certificate. The manager's first screen offers **ساخت اولین دسته**. Add individual counter logins with `docker compose exec app python manage.py shop_user clerk1`.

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

- On **موجودی**, search by code or name. Entering or scanning an exact code opens the piece or location. Filter by category, location, sale status or **نیاز به تکمیل**, then use **خروجی اکسل** to export all matching rows. Use **اکسل و عکس‌ها (ZIP)** on inventory, search results or an individual location to save that workbook with code-stamped JPEGs such as `photos/NimS0012.jpg`. The workbook still lists pieces awaiting a photo. If a previously uploaded original is unavailable, the ZIP lists the affected codes in `photo-errors.txt`.
- For **مانکن‌ها و گاوصندوق‌ها**, open a location to see its pieces and display groups, print QR labels or start a count. Scan, type or mark the photographed piece as seen. Reopening a count resumes the snapshot. Close it to save the dated discrepancy report.
- In **ثبت فروش**, scan or enter a piece. Add any linked pieces that the buyer is taking. Complete missing weights and fees, enter the 18k gram rate, review the estimate, enter the agreed total and confirm the buyer. The receipt uses Tehran time and the sales details saved at confirmation.
- Managers can create categories and locations, add aliases, correct stock from a closed count, export sales with buyer details and reverse a sale to a specified restocking location.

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

The restore verifies the archive and requires a database and photo volume with no existing records. Sign in using a user from the backup. Verify a mannequin photo, a piece record, a customer, a receipt and a stocktake report. A fresh Caddy volume issues a new root certificate, which recovered clients can trust using the certificate procedure above.

## Verification

Run the PostgreSQL integration tests with `docker compose exec -e BEHIND_HTTPS_PROXY=0 app python manage.py test --noinput`. The suite covers inventory codes under concurrency, one sale per piece, duplicate confirmation, buyer identity, pricing and history, stocktake discrepancies, uploads, code-named ZIP photos and a 520-piece filtered export.

A browser release script uses Chromium and a test camera with a QR code, and blocks requests to anything outside the selected demo origin. Install Playwright in a local development environment alongside the Python dependencies and install its Chromium browser. Use a fresh demo for each run.

```sh
python -m pip install -r requirements.txt playwright
python -m playwright install chromium
python demo/browser_check.py https://localhost:8443 --screenshots docs/screenshots
python demo/browser_check.py https://localhost:8444 --both
```

[Empty live installation](docs/screenshots/live-first-run.png) · [Desktop inventory](docs/screenshots/desktop-inventory.png) · [Desktop mannequin](docs/screenshots/desktop-mannequin.png) · [Mobile checkout](docs/screenshots/mobile-checkout.png) · [Mobile receipt](docs/screenshots/mobile-receipt.png) · [Mobile stocktake](docs/screenshots/mobile-stocktake.png)

[Demo photo sources](demo/photos/SOURCES.md)
