# Google Drive MCP Server (Drive only, locked down)

A self-hosted MCP server that gives Claude access to Google Drive. It runs on infrastructure you own, uses an OAuth client in your own Google Cloud project, and accepts only the Google accounts you list.

Compared with the fork it is based on, this version:

- exposes **Drive tools only**. The Docs, Sheets and Slides editor tools are gone.
- has **no sharing tools**. Claude can read who has access to a file, but cannot grant, change or revoke access, and cannot transfer ownership.
- has **no permanent delete**. Files can only be moved to the trash and restored from it.
- accepts **only allowlisted Google accounts** (`WORKSPACE_MCP_ALLOWED_GOOGLE_ACCOUNTS`).
- accepts **only claude.ai as an OAuth client** (`WORKSPACE_MCP_ALLOWED_CLIENT_REDIRECT_URIS`).
- can keep its OAuth state in **Google Cloud Storage**, so it runs on Cloud Run with scale-to-zero.

Deployment on Google Cloud Run, step by step (German): **[docs/cloud-run.md](docs/cloud-run.md)**.

The connector URL to paste into claude.ai is `https://<your-domain>/mcp`. The `/mcp` path matters.

## Tools

| Tool | What it does |
|---|---|
| `search_files` | Query-based search across every drive the account can reach |
| `list_recent_files` | Most recently modified files, excluding trashed ones |
| `get_file_metadata` | Metadata for a single file by ID |
| `read_file_content` | Extract text from Docs, Sheets, PDF, and Office files |
| `download_file_content` | Raw bytes, returned inline as base64, capped at 25 MB by default |
| `list_drive_items` | List the children of a folder |
| `create_file` | Create a file or folder, converting to a native Google type unless told not to |
| `create_drive_folder` | Create a folder |
| `create_resumable_upload_session` | Return an upload URL so large files go straight to Google instead of through Claude |
| `import_to_google_doc` | Import Markdown, DOCX, TXT, HTML, RTF, or ODT and convert to a native Doc |
| `copy_drive_file` | Copy a file |
| `update_drive_file` | Rename, describe, star, or move between folders (metadata only) |
| `trash_drive_file` | Move a file or folder to the trash, or restore it with `restore=True` |
| `get_drive_shareable_link` | Show a file's link and current permissions (read-only, changes nothing) |
| `get_drive_file_permissions`, `check_drive_file_public_access` | Inspect who has access (read-only) |

Removed on purpose: `manage_drive_access`, `set_drive_file_permissions`, the sharing and trash flags of `update_drive_file` (trash has its own tool so it can be allowed separately in claude.ai), and all `docs_*`, `spreadsheets_*` and `presentations_*` tools. There is no tool that calls `files.delete` or `emptyTrash`.

## Security model

- **Your Google Cloud project.** You create the OAuth client, so the consent screen names your project and the access tokens are issued to it.
- **OAuth 2.1 with claude.ai.** claude.ai registers itself dynamically and signs in through this server, which forwards to Google. Requests without a valid token get `401`.
- **Account allowlist, enforced three times.**
  1. In the OAuth callback, before the server issues a token. A rejected account sees an error page naming the account.
  2. On every request with a token, so removing an account from the list locks it out at once.
  3. Before any tool loads Google credentials.

  In OAuth 2.1 HTTP mode the server refuses to start without the allowlist, unless `WORKSPACE_MCP_ALLOW_ANY_GOOGLE_ACCOUNT=true` is set deliberately.
- **Client allowlist.** With `WORKSPACE_MCP_ALLOWED_CLIENT_REDIRECT_URIS=https://claude.ai/api/mcp/auth_callback`, the server refuses both registration and authorization for any other redirect URI.
- **Stored state is encrypted.** Client registrations and Google tokens are Fernet-encrypted with a key derived from `FASTMCP_SERVER_AUTH_GOOGLE_JWT_SIGNING_KEY` before they are written to storage. Google Cloud Storage adds encryption at rest on top.
- **No telemetry.** The server talks only to Google APIs and to the MCP client. The one exception is that `create_file` and `import_to_google_doc` can fetch a URL you give them. That fetch has SSRF protection: no private or internal addresses, and DNS pinning.
- **No stored copies of your files.** Downloads and uploads are held in memory or in a temporary file for the duration of the call.

Because the allowlist does the access control, the OAuth consent screen can be published ("In production"). In "Testing" mode, Google expires refresh tokens after 7 days. See [docs/cloud-run.md](docs/cloud-run.md) for what Google shows an unverified app.

## Scopes

`openid`, `userinfo.email`, `userinfo.profile`, and `drive`. The `drive.readonly` and `drive.file` scopes are covered by `drive`. Read-only mode (`WORKSPACE_MCP_READ_ONLY=true` or `--read-only`) drops the write scopes and disables every mutating tool.

## Local development

```bash
cp env.example .env      # fill in the client ID and secret
uv sync --extra gcs
uv run main.py --transport streamable-http
```

The server listens on `http://localhost:8000/mcp`. For local use, add `http://localhost:8000/oauth2callback` as an authorized redirect URI on the Google OAuth client.

Tests:

```bash
uv run --with pytest python -m pytest tests -q
```

### Local use with Claude Desktop (stdio)

Comment out `WORKSPACE_MCP_TRANSPORT`, `MCP_ENABLE_OAUTH21` and `WORKSPACE_MCP_STATELESS_MODE`, then set `USER_GOOGLE_EMAIL`, `MCP_SINGLE_USER_MODE=1` and `WORKSPACE_MCP_CREDENTIALS_DIR=./store_creds`, and run `uv run main.py --single-user`. In this mode the `start_google_auth` tool starts the browser sign-in. The account allowlist applies here too when it is set.

## Environment variables

| Variable | Required | Default | What it does |
|---|---|---|---|
| `GOOGLE_OAUTH_CLIENT_ID` | Yes | none | OAuth client ID from Google Cloud |
| `GOOGLE_OAUTH_CLIENT_SECRET` | Yes | none | OAuth client secret (Secret Manager on Cloud Run) |
| `WORKSPACE_MCP_ALLOWED_GOOGLE_ACCOUNTS` | Yes for OAuth 2.1 over HTTP | none | Comma-separated Google accounts allowed to sign in |
| `WORKSPACE_MCP_ALLOWED_CLIENT_REDIRECT_URIS` | Recommended | any | Allowed MCP client redirect URIs; for claude.ai `https://claude.ai/api/mcp/auth_callback` |
| `FASTMCP_SERVER_AUTH_GOOGLE_JWT_SIGNING_KEY` | Recommended | derived from client secret | Fixed key for issued tokens and storage encryption (Secret Manager on Cloud Run) |
| `WORKSPACE_MCP_OAUTH_PROXY_STORAGE_BACKEND` | No | `memory` | `memory`, `disk`, `gcs` or `valkey`. Use `gcs` on Cloud Run |
| `WORKSPACE_MCP_OAUTH_PROXY_GCS_BUCKET` | With `gcs` | none | Bucket for the OAuth state |
| `WORKSPACE_MCP_OAUTH_PROXY_GCS_PREFIX` | No | `oauth-proxy/` | Object prefix in the bucket |
| `WORKSPACE_EXTERNAL_URL` | Yes when deployed | none | Public base URL, used for the OAuth endpoints |
| `GOOGLE_OAUTH_REDIRECT_URI` | No | `<base URL>/oauth2callback` | Callback URI; must match the one on the OAuth client |
| `WORKSPACE_MCP_TRANSPORT` | No | `stdio` | `streamable-http` for a deployed server |
| `MCP_ENABLE_OAUTH21` | No | `false` | Multi-user OAuth 2.1 mode (needed for claude.ai) |
| `WORKSPACE_MCP_STATELESS_MODE` | No | off | No per-session state on disk; recommended for Cloud Run |
| `WORKSPACE_MCP_ALLOW_ANY_GOOGLE_ACCOUNT` | No | off | Explicitly run OAuth 2.1 over HTTP without an allowlist |
| `WORKSPACE_MCP_READ_ONLY` | No | off | Drop write scopes and disable mutating tools |
| `PORT` / `WORKSPACE_MCP_PORT` | No | `8000` | Port to bind; Cloud Run sets `PORT` |
| `DOWNLOAD_FILE_CONTENT_MAX_MB` | No | `25` | Largest file `download_file_content` returns inline |

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Server exits with `WORKSPACE_MCP_ALLOWED_GOOGLE_ACCOUNTS must be set` | Set the allowlist; it is mandatory for OAuth 2.1 over HTTP. |
| Browser shows "Konto nicht freigegeben / Account not allowed" | You signed in with an account that is not on the allowlist. |
| `invalid_redirect_uri` when connecting | The MCP client is not claude.ai, or `WORKSPACE_MCP_ALLOWED_CLIENT_REDIRECT_URIS` is wrong. |
| `redirect_uri_mismatch` from Google | The Google OAuth client is missing `https://<your-domain>/oauth2callback`. |
| Sign-in sends you to `localhost` | `WORKSPACE_EXTERNAL_URL` is not set to the public URL. |
| claude.ai asks to reconnect after each cold start | Storage backend is not `gcs`, or the signing key changed between deployments. |
| A POST returns 405 | The connector URL is missing the `/mcp` path. |

## Attribution

This is a fork of [google_workspace_mcp](https://github.com/taylorwilsdon/google_workspace_mcp), via the Drive-focused fork by Atlantic Labs AI. The OAuth machinery, server scaffold, tool registry and Drive helpers come from those projects.

## License

MIT, inherited from upstream. See [LICENSE](LICENSE).
