# Paired devices

A paired device is another browser or phone that uses this host's workspace. Chats, runs, watches and credentials stay on the host. The device reads and acts through the host that owns the work. Chaathans opens no new network port for it. The device reaches the existing loopback listener through SSH local port forwarding.

## Pair a device

1. On the host, open **Settings → Devices** and choose **Pair a device**.
2. Choose what the device can see: every project and standalone chat, or only selected projects. Then choose **Create pairing code**.
3. On the other device, forward the host's port. The dialog shows the command with the current port:

   ```sh
   ssh -N -L 8123:127.0.0.1:8123 USER@HOST
   ```

   Replace `USER@HOST` with how you reach the host over SSH. On a phone, use an SSH app with local port forwarding. The desktop picks a new port each time it starts, so forward the port shown in the dialog.
4. On the device, open the pairing link from the dialog, or open `http://127.0.0.1:8123/companion` and type the code. Name the device and choose **Pair**.

The dialog reports when pairing succeeds. A code expires after five minutes and works once. Five incorrect attempts disable it. Creating a new code or closing the dialog cancels the previous one.

## Device access

Every device starts read-only. It can see the chats, run results, evidence, pending drafts and watch status of its projects. It cannot see project paths, files outside chat evidence, settings, providers, memories or extensions. It cannot start a chat, queue a turn or answer an agent's question.

The owner can allow two more abilities separately for each device:

- **Steer running chats.** The device can send a correction to a turn that is already running. If nothing is running, the request is refused rather than starting or queuing a turn.
- **Approve drafts.** After it shows the exact draft, the device can approve or decline a file edit, a release report, a reviewed Git action or a reviewed GitHub reply. Approval uses the same checks as the host, so a stale draft is still refused. Proposals that change themes, rules, sidebar views or watches stay on the host.

Messages and decisions from a device record the device name. **Revoke** ends access immediately, and the device's next request is refused. A device can also unpair itself. Pairing the same browser again replaces its earlier access.

## Security model

- Only an owner session can create codes, change access or revoke a device. That session uses the desktop's launch credential or the URL printed by `chaathans serve`. Do not open that launch URL on another device. Pair the device instead.
- The host stores a SHA-256 hash of each pairing code until it is used and of each device secret. Neither value is stored in plain text.
- The device cookie is `HttpOnly` and `SameSite=Strict` and is scoped to `/companion/api`. Owner endpoints under `/api` never receive it and do not accept it. Each host uses its own cookie name, so a device can pair with two hosts.
- Device requests use the host's existing loopback and origin checks. The device API also refuses cross-site and same-site fetch metadata. It requires an `Origin` header and a JSON body for every change. Its responses are not cached.
- The SSH tunnel encrypts traffic between the device and the host. Anyone who can use the forwarded port on the device can attempt to pair while a code is active. They still need the code.

## Not covered yet

There is no QR code yet. Copy the link or type the code. The host's own transcript does not yet label messages sent from a device, although the host records the device name. Answering an agent's question and cancelling a run stay on the host.

## Test

```sh
uv run pytest tests/test_companions.py
```

The tests cover single-use codes, expiry, lockout and cancellation, hashed storage, cookie scope, owner-only management, project scope, redaction, steering only a running turn, draft-only approvals, revocation, and origin and content-type checks.
