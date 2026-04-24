# Exporting X (Twitter) cookies in Netscape format

yt-dlp needs cookies because X disabled guest API access on 2023-07-01.
Without cookies the stream probe returns 401/403.

## Chrome / Brave / Edge

1. Install the extension [Get cookies.txt LOCALLY](https://chrome.google.com/webstore/detail/cclelndahbckbenkjhflpdbgdldlbecc).
   (Verify the extension is the "LOCALLY" one — older variants exfiltrate cookies.)
2. Log into https://x.com with a burner or personal account.
3. Click the extension icon → "Export" with **Netscape** format.
4. Save the file as `cookies.txt`.

## Firefox

1. Install [cookies.txt (by Lennon Hill)](https://addons.mozilla.org/firefox/addon/cookies-txt/).
2. Log into x.com.
3. Click the icon → "Current site" → copy / download.

## Placing the file

Local development:
```
cp ~/Downloads/cookies.txt ./cookies.txt
chmod 600 ./cookies.txt
```
Set `COOKIES_PATH=./cookies.txt` in your `.env`.

VPS deployment:
```
scp cookies.txt vps:/etc/mts/cookies.txt
ssh vps 'chown mts:mts /etc/mts/cookies.txt && chmod 600 /etc/mts/cookies.txt'
```

## Refreshing

Cookies typically last weeks on X but can expire earlier if:
- You log out of that account elsewhere
- X invalidates the session (suspicious activity, 2FA prompt)
- The `auth_token` / `ct0` rotate

When the ingestor logs repeated `ytdlp_probe_failed` with HTTP 401/403,
re-export and replace the file. v1 will automate this via Playwright headless.

## Security note

The cookies file grants login-equivalent access to that X account.
Keep it `chmod 600`, don't commit it, and prefer a dedicated burner account.
