# Mana Rythu Mitra – Database Backup, Recovery & Storage Guide

## 1. Local Development Backup (SQLite)

Run from the project root (`c:\Users\deepu\OneDrive\Desktop\rythumitra`) in Windows PowerShell:

### Create a timestamped backup
```powershell
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
Copy-Item "db.sqlite3" "db_backup_$stamp.sqlite3"
```

### Restore from a backup
1. Stop the Django dev server (`Ctrl+C`).
2. Back up the current database just in case:
   ```powershell
   Copy-Item "db.sqlite3" "db_before_restore.sqlite3"
   ```
3. Restore the chosen backup:
   ```powershell
   Copy-Item "db_backup_YYYYMMDD_HHMMSS.sqlite3" "db.sqlite3" -Force
   ```
4. Verify schema & record counts:
   ```powershell
   .\venv\Scripts\python.exe manage.py check
   .\venv\Scripts\python.exe manage.py showmigrations
   ```

> **Never commit `db.sqlite3`, backup files, `.env`, or uploaded `media/` files to Git.**

---

## 2. Production Backup & Recovery (Render PostgreSQL)

### Automated Render backups
- Enable **automated daily backups / point-in-time recovery** in the Render PostgreSQL dashboard (plan-dependent).

### Manual export with `pg_dump`
Using Render's **External Database URL** (set only in your local terminal session, never committed):
```powershell
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
pg_dump --format=custom --no-owner --no-privileges --dbname="$env:RENDER_DATABASE_URL" --file="rythumitra_prod_$stamp.dump"
```

### Restore with `pg_restore` (to a staging or empty recovery DB first!)
```powershell
pg_restore --clean --if-exists --no-owner --no-privileges --dbname="$env:TARGET_DATABASE_URL" "rythumitra_prod_YYYYMMDD_HHMMSS.dump"
```

### Post-recovery verification checklist
1. Run `python manage.py check`
2. Run `python manage.py showmigrations` (confirm `farmers 0001..0011` and `rentals 0001..0003` are applied)
3. Verify table counts (`Farmer`, `Buyer`, `CropListing`, `BuyerOffer`, `Renter`, `Equipment`, `RentalBooking`, `EquipmentReview`)
4. Run a smoke test for Farmer login, Buyer marketplace, Equipment search, and Owner booking dashboard
5. Schedule periodic OTP cleanup:
   ```bash
   python manage.py cleanup_expired_otps --days 7
   ```

---

## 3. Media Storage Persistence Limitations on Render

- Currently, Mana Rythu Mitra stores uploaded images locally under `MEDIA_ROOT = BASE_DIR / 'media'` (`FileSystemStorage`).
- **On Render (`DEBUG=False`), local `media/` is ephemeral and NOT served by Django (`config/urls.py` only serves `MEDIA_URL` when `DEBUG=True`).**
  - Uploaded equipment photos (`Equipment.photo`), crop listing photos (`CropListing.crop_photo`), and disease report images (`CropDiseaseReport.image`) will be **lost on every redeploy/restart** and return **HTTP 404** in production until persistent storage is configured.
- **Future permanent storage options (none installed/purchased yet):**
  1. **Cloudflare R2 (S3-compatible):** Generous free tier, zero egress fees, works across redeploys & multiple instances.
  2. **Cloudinary:** Free tier + built-in CDN & image resizing.
  3. **Render Persistent Disk:** Simple config, paid add-on, single-instance only.
  4. **AWS S3:** Industry standard via `django-storages`.
- **Keep local `MEDIA_ROOT` only for local development/testing.**

---

## 4. SMS Provider Status

- No paid SMS provider is integrated yet.
- `farmers/services/sms_service.py` stays provider-independent and reads `SMS_PROVIDER`, `SMS_PROVIDER_API_KEY`, `SMS_GATEWAY_URL`, and optional `SMS_SENDER_ID` from environment variables.
- When `DEBUG=False` and no HTTPS SMS provider is configured, OTP issuance safely **fails closed** (no OTP leaked, no bypass authentication).
