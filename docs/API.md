# API notes for the frontend

The backend implements the Ora API contract v2 (`ora/api-contract.md` in the
project files) as written. This page lists only what it adds on top. All
additions are optional fields or new routes, so the contract's calls work
unchanged. Full schemas: `/docs` on the running API.

## Added fields

- `Event.upload_url`: the guest link (`FRONTEND_URL/e/<event_token>`). `Event.created_at`.
- `Event.settings.ai_assist` (default true) and `Event.settings.face_search` (default false). Both can be sent in `PATCH /events/{id}` `settings`.
- `Media.origin`: `"camera" | "roll" | "upload"`. `Media.file_size`.
- `Media.ai` (host views only): `{quality_score, flags: string[], tags: string[], caption, checked}`. Flags are any of `blurry, too_dark, too_bright, obstructed, accidental, unsafe`. Filled a few seconds after upload.
- Guest upload response also has `duplicate: bool` (true when a retried `client_id` was already stored).
- `GET /guest/{token}` `settings.face_search`.
- `GET /guest/{token}/mine` items also carry `status` and `url` (null until developed).
- `GET /events/{id}/guests` items also carry `joined_at`.
- `GET /events/{id}/wall` also returns `server_time`. Use the newest `uploaded_at` you hold as `since`.
- `GET /auth/me` also returns `plan` (limits) and `usage: {events}`.

## Added query parameters

- `GET /events/{id}/media`: `flagged=true|false`, `tag=<tag>`. `per_page` up to 200.
- `GET /events/{id}/media/download.zip`: `status` also accepts `all`.
- `POST /events/{id}/media/bulk`: `action` also accepts `"pending"` (move back to review).

## Added routes

| Route | What it is for |
| --- | --- |
| `POST /events/{id}/close` | End the event now (guests can no longer upload, face data deleted). |
| `POST /events/{id}/rotate-token` | New guest link and QR code; the old one stops working. |
| `GET /events/{id}/qr`, `GET /events/{id}/qr.png` | QR info and a printable 1024px PNG. |
| `DELETE /events/{id}/media/{media_id}` | Delete one item. |
| `GET/POST/DELETE /events/{id}/photographer-link` | Show, create (or replace) and revoke the upload-only photographer link: `{url, token}`. URL is `FRONTEND_URL/p/<token>`. |
| `GET /photographer/{token}` | Public: `{event_name, host_name, status}` for the photographer upload page. |
| `POST /photographer/{token}/upload` | Public, multipart `file`, `photographer_name?`, `client_id?`. Approved straight away. |
| `PATCH /guest/{token}/me` | Guest changes their name: `{name}` with `X-Guest-Token`. |

## Behaviour to handle

- **Find my photos needs consent.** `POST /share/{token}/find-me` takes multipart `selfie` **and `consent=true`**; without it the answer is 422 `consent_required`. Other answers: 501 `face_search_not_available` (no face worker: hide the button), 403 `face_search_off` (host has it off), 422 `no_face_found`, 503 `face_service_unavailable`.
- **Plan limits** answer 402 with `detail: "plan_limit:<events|media|photographer_link|face_search|share_link_hours>"`.
- **Guest errors:** 403 `event_ended`, 401 `invalid_guest_token`, 401 `guest_token_required` (disposable mode needs a joined guest), 409 `shot_limit`.
- **Rate limits** answer 429 with `Retry-After`. Host bulk upload allows 240 files a minute per IP; space parallel uploads and retry after the header's seconds.
- **Old QR codes** point to `FRONTEND_URL/upload/<event_token>`. Keep that route in the frontend (redirect to `/e/<event_token>`).
- Unsafe guest uploads in events without approval are returned as `approved`, then moved to `pending` by the background check a few seconds later.
