Phoenix Vision Cloudflare route

Decision

Use a gated Cloudflare subdomain with Cloudflare Tunnel. Do not use SSH for Phoenix Vision control. Do not use Tailscale for Phoenix Vision control.

How it works

Phoenix Vision engine stays on the Windows PC at 127.0.0.1 port 8765.
Phoenix Vision black and white console stays on the Windows PC at 127.0.0.1 port 8766.
cloudflared runs on the Windows PC and opens an outbound tunnel to Cloudflare.
The gated subdomain points through Cloudflare Tunnel to the local console.
Phoenix connects to the gated subdomain over HTTPS.
Live desktop stream, voice events, mouse actions, keyboard actions, Playwright actions, full takeover, emergency stop, and proof all travel through that gated route.

Gate rule

Cloudflare Access gates the subdomain. Zenas sets the access rule. Phoenix uses a service token or approved access session through secure storage. No password is pasted in chat. No tunnel token is pasted in chat. No engine token leaves the PC except through the gated console proxy.

Why this is better

No open inbound port on the PC.
No SSH session for control.
No Tailscale route.
Works from the internet.
Subdomain can be revoked instantly.
Access can be revoked instantly.
Tunnel can be stopped instantly.
Live stream stays back to back.
Full control stays gated.

Needed from Zenas

The exact subdomain he wants.
Cloudflare Access approval for that subdomain.
Tunnel token through secure entry when the tunnel is created.

Free subdomain route

Zenas owns no domain. Phoenix Vision uses cursor.kilomene1960.workers.dev as the free gated Cloudflare subdomain. The PC agent connects outbound by secure WebSocket to that relay. Phoenix connects to the same gated relay. No domain purchase. No SSH. No Tailscale.

## Master password vault voice login

Phone voice no longer uses one time codes. Phoenix opens a 15 minute secure setup window through the gated relay. Zenas opens https://cursor.kilomene1960.workers.dev/voice and creates the master password on that HTTPS page only. The password never goes through chat, files, or logs. The relay stores only a PBKDF2 SHA256 verifier with random salt and 50000 iterations, the inside the Cloudflare Workers WebCrypto PBKDF2 maximum and free CPU budget in Durable Object storage.

After setup, Zenas logs in anytime on the voice page with the master password, then connects the real phone microphone. Sessions last 12 hours, are stored hashed, and logout revokes the session. Five failed logins lock the vault for 15 minutes, with rate limits on setup and login. Recovery is Phoenix opening a new gated setup window, Zenas setting a new master password on the page, and all old sessions are revoked.

## Relay authority

The relay carries sight, voice, instructions and actions inside a locally armed session. Arm and settings routes are not forwarded by the worker or the relay agent. Disarm and stop are forwarded. Guide and dry run are local choices and hold every mutating path until Zenas changes mode or taps Give full access on the computer.
