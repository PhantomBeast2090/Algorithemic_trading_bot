# Upstox Setup Guide (Beginner)

This guide takes you from zero to a working Upstox API connection for **paper
trading** with Upshot Trade. No real money is used.

## 1. Create an Upstox account

1. Sign up at [upstox.com](https://upstox.com) or via the Upstox mobile app.
2. Complete **KYC**: PAN, Aadhaar (mobile-linked for OTP), bank account, selfie/signature.
3. Wait for account activation (a few hours to ~2 days).

> You do not need to deposit real money. We only use the sandbox for paper trading.

## 2. Create an API app

1. Open the Developer Console: <https://account.upstox.com/developer/apps>.
2. Click **New App**.
3. Set:
   - **App name:** `upshot-trade`
   - **Redirect URI:** `http://localhost:8000/auth/upstox/callback`
     (must match `UPSTOX_REDIRECT_URI` in `.env` exactly)
4. Save. Copy the **API Key** (Client ID) and **API Secret** (Client Secret).

> Keep the secret private. Never commit it or paste it anywhere public.

## 3. Configure `.env`

```dotenv
UPSTOX_CLIENT_ID=your_api_key
UPSTOX_CLIENT_SECRET=your_api_secret
UPSTOX_REDIRECT_URI=http://localhost:8000/auth/upstox/callback
UPSTOX_SANDBOX=true
UPSTOX_SANDBOX_ACCESS_TOKEN=your_sandbox_token
```

## 4. Create a sandbox token for paper orders

In the Upstox Developer Apps page, open the Sandbox section, create your sandbox
app if needed, then click **Generate** to copy the sandbox access token. Paste it
into `.env` as `UPSTOX_SANDBOX_ACCESS_TOKEN`.

This token is separate from the daily OAuth token below. The sandbox token is
used only for paper order APIs; the daily OAuth token is still used for live
market quotes.

## 5. Authenticate for market data (daily)

Upstox access tokens expire around **03:30 IST** each day and there is no
long-lived refresh token, so you re-authenticate once per trading day.

```bash
# 1. Get the login URL
upshot auth-url

# 2. Open it in a browser, log in, approve. You'll be redirected to
#    http://localhost:8000/auth/upstox/callback?code=XXXX (the page may 404 —
#    that's fine, just copy the code value from the address bar).

# 3. Exchange the code for a token (stored in .secrets/upstox_token.json)
upshot auth-token XXXX

# 4. Verify
upshot auth-status
```

## 6. Sandbox vs live

- With `UPSTOX_SANDBOX=true`, order APIs use `UPSTOX_SANDBOX_ACCESS_TOKEN`
  for paper trades. No real money is used.
- Live market data (quotes/ticks) uses the daily OAuth token from
  `upshot auth-token`.

## Troubleshooting

- **`No valid Upstox access token`**: run the `auth-url` → `auth-token` flow again.
- **`UPSTOX_SANDBOX_ACCESS_TOKEN is not set`**: generate a sandbox token in the
  Upstox Developer Apps sandbox section and add it to `.env`.
- **Redirect URI mismatch**: the value in the Developer Console must exactly match `.env`.
- **401 Unauthorized**: token expired — re-authenticate.
