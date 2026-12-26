# Hosting

Backend on a small server with Docker, website on Vercel. Tested on 2 cores and 2 GB of memory next to other apps: a digital
1,000-page PDF was read in 9 s, and 36 s with the search index. Scanned files are much slower there, because one worker runs instead of six.

## Backend
Needs Docker, and Caddy in a Docker network.

1. Copy this repository to the server and create `deploy/.env` (`chmod 600`):

   | Setting | Value |
   |---|---|
   | `DB_PASSWORD`, `API_KEY` | Two different random values: `openssl rand -hex 32` |
   | `PROXY_NETWORK` | The Docker network Caddy is in: `docker network ls` |
   | `PUBLIC_URL` | `https://` and the address of this backend |
   | `WEB_ORIGIN` | `https://` and the address of the website |
   | `WORKERS` | `1` for 2 GB of memory. Raise `mem_limit` with it |
   | `MAX_UPLOAD_MB`, `MAX_PAGES` | For example `100` and `1500` |
   | `ALLOW_SIGNUP` | `false` once the accounts you need exist |
   | `GEMINI_API_KEY` | Optional |
   | `GROQ_API_KEY` | Optional backup for Gemini |

2. `cd deploy && docker compose up -d --build`
3. Add the address to the Caddyfile and reload Caddy:

   ```
   api.example.com {
   	request_body {
   		max_size 500MB
   	}
   	reverse_proxy docintel-api:8000
   }
   ```

After changing `deploy/.env`, run `docker compose up -d` again. Documents and the database are in the Docker volumes `docintel_files` and
`docintel_pgdata`. They are not backed up.

## Website on Vercel
Import the frontend repository and set these variables before the first deployment:

| Variable | Value |
|---|---|
| `API_URL` | The backend's `PUBLIC_URL` |
| `API_KEY` | The backend's `API_KEY`. Mark it as sensitive |
| `UPLOAD_ORIGIN` | The backend's `PUBLIC_URL` |
| `NEXT_PUBLIC_MAX_UPLOAD_MB` | The backend's `MAX_UPLOAD_MB` |

The site only answers on its production address. For your own domain, add `ALLOWED_HOSTS`. Then put the site's address into
`WEB_ORIGIN` in the backend.

**Why uploads take another way:** Vercel refuses requests over 4.5 MB. So the website asks the backend for a ticket, and the browser sends the
files straight to the backend. A ticket works for ten minutes, for one user and only for uploading. The API key and the session
never reach the browser's scripts.
