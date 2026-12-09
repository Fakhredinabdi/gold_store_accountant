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

4. Open the shop HTTPS address after trusting the local certificate. After signing in, choose **موجودی** and use **ساخت اولین دسته** from the inventory screen. Add individual accounts under **حسابداری → تنظیمات**. The account owner can assign inventory roles under **تاریخچهٔ تغییرات → نقش‌های فروشگاه**.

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
- In **فروش به مشتری**, select pieces by code, name, alias or scan. Enter the sale weight for gold and the fixed selling fee for coins. Complete missing purchase details in inventory and return to the saved draft. Enter the gram rate, apply any document discount and review the final amount before confirming.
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
2. Start a sale and add `NimS0012`. Use **عرفان عبدی**, synthetic mobile `09123456789`, gram rate `8000000`, sale weight `2.600` and a discount of `300000` toman. The amount due is `20500000` toman.
3. Reopen the left mannequin, start a count and scan `zj0003` twice. The chain remains in stock and the count records one observation. Search `nims۰۰۱۲` to open the sold piece and its receipt.
4. In a fresh demo instance, add both linked pieces and confirm a two-line sale. Start another instance with a new name and unused port to repeat either scenario.

## Accounting

از «انتخاب بخش» وارد «حسابداری» شوید. خرید و فروش با نرخ دستی هر گرم، مشتری و یک یا چند ردیف ثبت می‌شوند. برای مشتری جدید، نام و موبایل را وارد کنید. شمارهٔ یک مشتری قبلی، مشخصات او را از باشگاه بازیابی می‌کند.

برای خرید، «ورود به موجودی» با انتخاب دسته و محل یک قطعهٔ کارکرده و کد آن را همراه سند ثبت می‌کند. این گزینه را برای خرید ذوبی خاموش کنید. مبلغ قطعی دریافت یا پرداخت در بازبینی و رسید مشخص است. نرخ ثبت، سود و وضعیت پنل در جزئیات داخلی دیده می‌شوند.

اگر عملیات پنل آب‌شده انجام نشد، گزینهٔ انتظار را انتخاب کنید. از لاگ، معامله را باز کنید و برای اجرای بعدی فقط نرخ اجرا را وارد کنید. اگر تصمیم گرفتید وارد پنل نکنید، همان گزینه را ثبت کنید. اگر سند باید برگشت بخورد، مدیر دلیل را در «ثبت سند معکوس» ثبت می‌کند. برای برگشت فروش، محل بازگشت لازم است. لاگ دفتر قدیمی و رسیدهای تاریخی از مسیر بایگانی قابل مشاهده‌اند.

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

Managers can recover an accidental inventory deletion from «تاریخچهٔ تغییرات». «عملیات حذف و بازیابی» lists grouped and individual removals with their actor, timestamp, and remaining recoverable pieces. An older deletion can also be recovered from its individual history event. The recovery uses the original location when it is still active and reconnects pieces to their original group when the group remains active in that location.

### PostgreSQL point-in-time recovery

For database-wide recovery between encrypted backups, enable PostgreSQL WAL archiving with `deploy/compose.pitr.yaml`. Set `PITR_WAL_DIRECTORY` to a protected directory on separate encrypted storage. The directory needs write access for the PostgreSQL container user, UID 70 in the current Alpine image. Include the override in the deployment’s Compose file list. Restart the database with that file list, run `SELECT pg_switch_wal();` on the primary and verify that `pg_stat_archiver` shows recent successful archiving. Monitor both the archive directory and database disk usage. PostgreSQL retains unarchived segments when copying fails.

```sh
export PITR_WAL_DIRECTORY=/mnt/encrypted-backups/kamand-wal
export COMPOSE_FILE=compose.yaml:deploy/compose.pitr.yaml
docker compose --env-file "$SHOP_ENV" up -d --wait db
BACKUP_POINT_IN_TIME=1 ./deploy/backup.sh
```

Keep the existing logical backup schedule. Schedule physical base backups separately with `BACKUP_POINT_IN_TIME=1` and the same backup recipient and destination. Keep the archived WAL from the start of your oldest retained physical base backup onward, with its matching `pitr-*.tar.age` archives. PostgreSQL archives completed WAL segments, so the latest transactions after a disk failure depend on how recently a segment reached the archive. [PostgreSQL 16 recovery documentation](https://www.postgresql.org/docs/16/continuous-archiving.html).

Choose a physical base backup completed before the recovery timestamp and a fresh Compose project. The matching WAL archive is mounted read-only and the restored primary cannot archive to it. `PITR_PHOTO_BACKUP` optionally selects an encrypted logical backup taken at or after the recovery timestamp to supply any originals uploaded after the base backup.

```sh
SHOP_ENV=.env.restore PITR_WAL_DIRECTORY=/mnt/encrypted-backups/kamand-wal \
  ./deploy/restore-point.sh kamand-recovery /path/to/pitr-base.tar.age \
  /path/to/recovery-key.txt 2026-12-09T14:30:00+03:30
```

The script starts only the recovery database and restores the photos into that project. Verify the records at the requested time before reconciling with the running shop. To view recovered records in the app, use the matching application image and a separate host and port. Physical recovery carries the original database roles and their passwords.

## Verification

Run the PostgreSQL integration tests in a disposable Compose project using a test role with `CREATEDB`. Use `docker compose run --no-deps --rm -e BEHIND_HTTPS_PROXY=0 -e POSTGRES_USER=ganjineh_test -e POSTGRES_PASSWORD migrate python manage.py test --noinput` after provisioning that role and exporting its password locally. The suite covers inventory codes under concurrency, one sale per piece, duplicate confirmation, buyer identity, pricing and history, stocktake discrepancies, uploads, code-named ZIP photos and a 520-piece filtered export.

A browser release script uses Chromium and a test camera with a QR code, and blocks requests to anything outside the selected demo origin. Install Playwright in a local development environment alongside the Python dependencies and install its Chromium browser. Use a fresh demo for each run.

```sh
python -m pip install -r requirements.txt playwright
python -m playwright install chromium
python demo/browser_check.py https://localhost:8443 --screenshots docs/screenshots
python demo/browser_check.py https://localhost:8444 --both
# Supply eight unused gold piece codes in the isolated demo.
python demo/counter_browser_check.py https://localhost:8467 <eight-piece-codes> --screenshots .deploy/counter-screens
```

[Empty live installation](docs/screenshots/live-first-run.png) · [Desktop inventory](docs/screenshots/desktop-inventory.png) · [Desktop mannequin](docs/screenshots/desktop-mannequin.png) · [Mobile checkout](docs/screenshots/mobile-checkout.png) · [Mobile receipt](docs/screenshots/mobile-receipt.png) · [Mobile stocktake](docs/screenshots/mobile-stocktake.png)

[Demo photo sources](demo/photos/SOURCES.md)

## Release and recovery

Build the image from the commit approved for release. Keep the current image available by ID and test an encrypted pre-migration snapshot in an isolated project. Stop the live app while migrating, run `deploy/migrate.sh` with the live environment and Compose override, then start the new image. The migration role owns the schema. Gunicorn connects using the web role.

Before activation, the prior application image and the isolated restore of the pre-release database and photos are the rollback point. Preserve any intervening inventory and customer activity for reconciliation before restoring. After activation, stop checkout and accounting writes together by stopping the app. Preserve the current database, originals, and audit history. Restore a verified snapshot into an isolated project, reconcile the movements and any commits after the snapshot, then resume writes only after the balances and evidence agree.
