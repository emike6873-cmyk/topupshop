# TopUp Account Shop — Storefront & Admin Dashboard

A customizable, hardened **Web Storefront & Admin Dashboard** for selling digital accounts and Player ID top-ups (such as Free Fire Diamonds) with **Telebirr**, **Ebirr**, and **USDT** wallet top-ups.

## Features
- **Full Admin Customization (`/admin` -> Customize Store):** Store name, logo emoji, accent color, hero title/subtitle, announcement bar, footer text, maintenance mode, enable/disable Telebirr/Ebirr/USDT, ETB/USD rate, minimum top-up, support contact, and Telegram channel link.
- **Two Product Modes:**
  - **Instant Account Stock:** Paste lines or upload `.txt` files; delivered immediately on purchase.
  - **Player ID / Service Orders:** Buyers enter their Player ID / UID at checkout; orders queue in `/admin -> Orders` to Complete or Refund.
- **Security Built-In:**
  - PBKDF2-SHA256 password hashing (200k iterations), HMAC-verified CSRF tokens on every form, sliding-window rate limiting on login/register/topup, strict Content-Security-Policy (`script-src 'self'`), `X-Frame-Options: DENY`, `nosniff`, HSTS when `HTTPS_ONLY=1`, image magic-byte upload verification, in-admin password rotation, and Security Audit Log.

## Run Locally (Development)
1. Double-click `start_web.bat` or run:
   ```powershell
   .\.venv\Scripts\python.exe web_app.py
   ```
2. Open **http://127.0.0.1:5000** (and **http://127.0.0.1:5000/admin**).

## Publish Online (Public HTTPS URL for Chrome & Google)
1. Push this folder to a private GitHub repository (`.gitignore` excludes `.env`, `data/`, and `.venv/`).
2. Deploy via **Render** (using included `render.yaml`), **Railway**, or any **Docker / VPS** (`Dockerfile` included).
3. Set `ADMIN_PASSWORD` (strong password) and `HTTPS_ONLY=1` in the host's environment variables.
4. Once live on your public `https://yourdomain.com`, submit `https://yourdomain.com/sitemap.xml` in Google Search Console so Google indexes your store.

## Run Tests
```powershell
.\.venv\Scripts\pytest.exe -v
```
