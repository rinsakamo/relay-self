# E6 — closed Studio phone-browser entry (private LAN)

The phone is an authenticated **owner-operated text view** of one existing
Studio World Body, not a second Self, speech player, or public viewer account.
Comments enter the ordinary perception/communication decision path; a DEFER,
expiry, or no response is valid. The PC remains the sole presentation/speech
client. The phone has no access to renderer, speech feed, runtime control,
STOP, floor, memory, external account or arbitrary Console assets.

## Explicit opt-in

This is the existing E5 Studio entry plus a separately armed private HTTPS
listener. Without both LAN configuration and the explicit flag, there is no
second listener. Keep Gemma, Chibi, renderer, and PC Studio HTTP on localhost.

1. Check the actual private IPv4 address/interface and subnet of the WSL
   runtime (for mirrored mode, verify the interface actually owns the address).
   The same-Wi-Fi Android phone must be in that subnet. Do not use a wildcard
   or public address. Do not forward a router port.
2. Prepare a server certificate signed by a trusted local CA, with the exact
   private IPv4 address in its SAN and a restricted private key; the existing
   Console TLS validation checks address, chain, validity, and key. Install or
   trust only the intended CA on the authorized phone; do not ignore a browser
   certificate warning. OS/network/certificate setup must be done separately.
3. Extend the existing **private Studio** configuration (example addresses
   only; replace them with the actual interface and certificate paths):

   ```toml
   [console]
   access = "lan"
   address = "192.168.1.23/24"
   cert = "certs/studio.pem"
   key = "certs/studio-key.pem"
   ca = "certs/home-ca.pem"
   ```

4. Set credentials interactively on the PC, in the same exact config and Self
   scope. The secure LAN and loopback HTTP sessions have distinct password
   stores and cookie namespaces; phone logout does not revoke PC credentials.
   If the local HTTP credential already exists, do not reset it unnecessarily.

   ```sh
   relay console-password --config studio.toml --local-console-http
   relay console-password --config studio.toml
   relay studio --config studio.toml --arm-private-aituber --local-console-http \
     --port 8765 --studio-lan-port 8876
   ```

   The explicit high LAN port must be distinct from both PC HTTP and the
   local renderer. A failed listener retires the single Studio session; no
   implicit retry. The existing approved renderer/speaker setup stays on PC.
5. If required, configure only an explicitly approved Windows/Hyper-V
   firewall ingress for the chosen private subnet/port; no other ports or
   public networks. Visit `https://192.168.1.23:8876/` on the phone after its
   certificate is trusted. Login, select a previously admitted viewer or
   admit a new one, submit a comment, and watch the matching text response.
   A matching display name alone never recovers somebody's viewer identity;
   selection uses the server-issued stable viewer handle. This UI is only for
   the authorized owner, not for different untrusted viewers.

The browser uses same-origin requests, strict secure HttpOnly session cookies,
CSRF/Origin and exact path checks, no CORS, no audio or microphone permission.
A lost mutation response is not retried, and logout/expiry/disconnect clear
visible session content. The PC remains the only client with the speech feed.

## Test boundaries

CPU/ASGI and mock cognition only: no CA/key generation, actual socket bind,
LAN/firewall changes, GPU, physical model, speech synthesis, or Android
connection. Existing E5 exact candidate and its separately pinned local-only
physical supervisor kit remain unchanged. Testing the new E6 phone-enabled
candidate requires its new exact source, a distinct authorized LAN endpoint,
actual certificate/network setup and separate real-device approval.
