# Chaathans packages

## Try the app

On Apple Silicon, open `out/make/dmg/arm64/Chaathans-0.1.0-arm64.dmg` and drag Chaathans to Applications. You can also open `out/Chaathans-darwin-arm64/Chaathans.app` directly. The local build uses an ad-hoc signature. Developer ID distribution and notarization require a release identity.

Windows and Linux packages are in alpha.

On Debian, install the package for your CPU. On ARM64, install the local `.deb` with `sudo apt install ./chaathans_0.1.0_arm64.deb` or run the AppImage.

On Windows x64, run `Chaathans-0.1.0-win-x64-Setup.exe` for a current-user install. The installer includes Python and Node. The current Windows build supports local watches, the web workspace and host storage. Windows can discover native Copilot, Claude and Codex executables. Codex checks the local sandbox before using a restricted workspace. Isolated PR execution on Windows requires a running Linux container engine. Windows adapter sign-in and execution still need native release qualification.

On Linux, saving a SerpApi key across restarts requires an unlocked Secret Service keyring and `secret-tool`. Debian and Ubuntu package the client as `libsecret-tools`. Choose **This host session** to keep the key in memory.

Start with a chat or open a folder. Sign in to the coding client you want to use on that host. The app includes Python, Node, its web client and the locked provider adapters. Closing the last window leaves watches running. Reopen the workspace from the Dock on macOS or the tray on Windows or Linux. Quit Chaathans to stop its local service.

On Windows the native minimize, maximize and close controls share the workspace header. Use the menu button in the sidebar or press F10 to open the application menu.

The default host data directory is `~/Library/Application Support/Chaathans` on macOS, `%LOCALAPPDATA%\ChaathansData` on Windows and `$XDG_DATA_HOME/chaathans` on Linux. Linux defaults to `~/.local/share/chaathans`. For a disposable workspace, set `CHAATHANS_DATA_DIR` when launching the app or CLI. Each data directory has one active host.

Windows Setup can replace the entire `%LOCALAPPDATA%\Chaathans` installation directory. On the first ordinary launch, the desktop app or `chaathans serve` copies an existing default workspace to `%LOCALAPPDATA%\ChaathansData` and verifies the database. The original stays in place. Close other hosts first and allow enough disk space for a second copy. An existing destination database takes priority. If the destination contains other files without a database, back them up and clear the conflict before retrying.

Back up the legacy folder outside the installation directory **before** reinstalling or uninstalling an older release that has never run this migration. Explicit `--data-dir` and `CHAATHANS_DATA_DIR` selections skip migration.

## Build and test

Run from the repository root with Node 22.23.1, npm and uv available. Build on the OS and CPU architecture you intend to distribute.

```sh
npm ci --prefix ui
npm ci --prefix desktop
npm test --prefix desktop
npm run make --prefix desktop
npm run smoke --prefix desktop
```

The smoke test launches the packaged app with temporary data. It checks the folder selector bridge, web assets and authentication, closes the window while a compatibility watch runs, reopens the workspace and verifies that Quit shuts down the service. It prints the path to its screenshot.

For source development, run `uv sync`, `npm ci --prefix agents`, `npm run build --prefix ui`, then `npm start --prefix desktop`. On macOS the first launch creates a locally signed Chaathans development bundle. Later launches reuse it and load the current desktop and Python sources. Rebuild the UI after editing its source. The development bundle uses `~/Library/Application Support/Chaathans Development` by default. Its About window identifies it as a development build.

On macOS, `node desktop/scripts/smoke-identity.cjs --dev` verifies the Dock/application identity, helpers, product icon, version and About window with disposable data. To check an installed build and its bundled acknowledgments, pass the path to `Chaathans.app` instead.

To exercise the Finder launch path, run `uv run --no-project desktop/scripts/smoke-finder.py desktop/out/Chaathans-darwin-arm64/Chaathans.app`. It installs a temporary copy, starts it through Launch Services, waits for its private workspace and quits that copy.

To exercise signed-in providers, run `npm run smoke:providers --prefix desktop -- codex claude`. This uses the selected accounts for two turns per provider in temporary projects. It checks native file edits, a restored conversation after quitting and relaunching, and the opt-in power setting. Set `CHAATHANS_TEST_PACKAGE` to test an installed copy instead of the build directory.

| Platform | Output under `desktop/out/make` | Build prerequisites |
| --- | --- | --- |
| macOS | DMG and ZIP | Xcode Command Line Tools |
| Windows | Squirrel Setup EXE, RELEASES, full NuGet package and a separate unsigned x64 MSIX | Native Windows runner with Squirrel’s .NET tools and the Windows SDK for MSIX |
| Linux | AppImage, Debian package and ZIP | `dpkg-dev`, `fakeroot`, `squashfs-tools`, `zip`, GTK and Chromium runtime libraries. The GUI test also needs a display or Xvfb. |

A Mac or Linux build host can also produce the Windows x64 portable ZIP with `uv run --no-project --python 3.13 desktop/scripts/win-portable.py`. It uses the official Windows binaries for Electron, Node and CPython, verifies their pinned SHA-256 digests, and installs locked Windows wheels. With NSIS available, `uv run --no-project --python 3.13 desktop/scripts/win-installer.py` creates the offline current-user installer. The portable ZIP and NSIS package use manual updates. Squirrel supplies the Windows release-channel installer on a native runner.

After packaging the Windows x64 app, run `uv run --no-project --python 3.13 desktop/scripts/windows-msix.py` to produce a local MSIX under `desktop/out/make/msix/x64/`. Use `--store` with the three Partner Center identity values to build for later submission. See the [release guide](../docs/RELEASING.md#microsoft-store-identity).

For the Linux portable ZIP, extract the whole archive into a permanent folder and run `./Chaathans`. To add Chaathans to your desktop application menu, run `python3 portable-menu.py` from that folder. Run `python3 portable-menu.py --remove` before moving or deleting the extracted copy. A portable ZIP updates by replacing the extracted folder.

The AppImage contains the pinned AppImage type 2 runtime. Make the download executable before opening it. Linux needs the FUSE mount helper (`fusermount3` on Debian 12) or the AppImage runtime’s `--appimage-extract-and-run` option. The distribution-managed Debian package follows its package manager's update channel. The [native build workflow](../.github/workflows/native-packages.yml) tests packages on macOS, Ubuntu and Windows. Run it manually to download a set without publishing. The release workflow uses the same jobs. [Release process](../docs/RELEASING.md)

Each desktop package includes the product’s MIT license at `resources/LICENSE` and third-party acknowledgments at `resources/runtime/THIRD-PARTY-NOTICES.txt`. On macOS these paths start at `Chaathans.app/Contents/Resources`, with `LICENSE` and `runtime` directly inside that folder. Report packaging problems in the [issue tracker](https://github.com/adarshdigievo/chaathans/issues).

For headless use, build and verify the Python distribution after building the client.

```sh
npm run build --prefix ui
uv build --no-sources
uv run --no-project --python 3.13 desktop/scripts/check-headless.py
uv tool install ./dist/chaathans-0.1.0-py3-none-any.whl
chaathans agents install
chaathans serve
```

Open the authenticated URL printed by the host. Keep that URL private. The distribution check rebuilds the wheel from the sdist, compares the package files, installs the wheel in a new environment, authenticates a browser session and compares the served assets with the production client.

## Release channels

Local packages, manual CI builds and release builds check the latest stable GitHub release of `adarshdigievo/chaathans` by default. **Settings → Updates** compares the installed version with that release. Automatic checks run every six hours while the app is open. You can switch them off or check on demand. Checking alone never downloads an update or restarts the app.

Choose **Update and restart** on a Mac with Sparkle enabled, a Windows Squirrel installation or a user-owned Linux AppImage. The release needs the matching signed Mac ZIP, full Squirrel package or AppImage. Chaathans checks the selected version and SHA-256 digest again before installing. If the release changes, review the new offer. You can cancel while waiting for work to finish. If you quit while waiting, choose the update again after relaunch.

On Windows and Linux, use **Update and restart** only if you trust the Chaathans publisher on GitHub. The publisher controls both the executable and its SHA-256 checksum. Checking the digest detects changes since you chose the update, but a compromised publisher could replace both before you choose it. These GitHub updates carry no independent signature check and run with your access to the workspace.

On macOS, install the first Sparkle-enabled build in a writable Applications folder. Sparkle verifies the ZIP against its `.zip.sig` file and the public key in your installed app before extraction. If you launched Chaathans with `CHAATHANS_DATA_DIR` on macOS, use the manual installer and reopen it from the same shell with the same setting. Launch Services can drop the workspace override during a restart, so Chaathans hides the automatic restart option for these sessions. When an in-place update is unavailable, **Download and open DMG** verifies the disk image and opens it in Finder. Quit Chaathans, drag the new app to Applications and reopen it. Other direct installs offer a verified download or a link to the release if no suitable file has a GitHub digest. MSIX installations use their package source for updates.

For a local Mac package, set `CHAATHANS_SPARKLE_PUBLIC_KEY` to the [release public key](../docs/RELEASING.md#enable-in-place-mac-updates) before packaging. The build checks the pinned Sparkle framework archive and includes its license. Run `node desktop/scripts/smoke-sparkle.cjs` after packaging to test rejection of a forged signature and an actual upgrade and relaunch with an isolated workspace and temporary keys. Developer ID builds in Applications without Sparkle can still use Electron’s native updater with a signed ZIP.

Set `CHAATHANS_GITHUB_UPDATES=0` when running `npm run package --prefix desktop` or `npm run make --prefix desktop` to build without a feed. Development sessions keep checks off. Distributors using `CHAATHANS_PUBLIC_BUILD=1` can opt in with `CHAATHANS_GITHUB_UPDATES=1`. A signed channel takes precedence.

Both channels wait for active work and open terminals before restarting. The service keeps queued jobs and pauses new dispatches. Cancel the pending update to resume dispatching immediately. Before installation, the main process checks the artifact digest again and asks the host for a private SQLite backup. macOS and Windows pass the verified local artifact to their native installers. A user-owned Linux AppImage installs the verified replacement atomically and keeps the previous executable with a `.previous` suffix.

### Signed update channel

A distributor can also enable in-place installation by embedding a signed stable-release manifest address at build time.

A distributor opts into a public build with `CHAATHANS_PUBLIC_BUILD=1`. To enable desktop updates too, set `CHAATHANS_RELEASE_CHANNEL` to a local JSON file with the HTTPS `manifest` address and the publisher’s PEM-encoded Ed25519 `publicKey`. Setting the channel also enables the public signing checks. The address can contain `{platform}` and `{arch}`. Keep the release private key outside the repository and distributed files.

On macOS, set `CHAATHANS_MAC_SIGN_IDENTITY` to the full Developer ID Application certificate name and `CHAATHANS_NOTARY_PROFILE` to a stored `notarytool` Keychain profile. The build signs the app and disk image, submits both to Apple for notarization, and validates the stapled tickets before it returns the release artifacts.

On Windows, run the Squirrel build on a native Windows runner. Set `CHAATHANS_WINDOWS_CERT_SHA1` to the 40-digit SHA-1 thumbprint of the signing certificate in the Windows certificate store. The build verifies the Authenticode signatures on the installed executable in the staging directory and the finished Setup installer against that certificate. Squirrel’s Add or Remove Programs icon points to `desktop/assets/chaathans.ico` at the corresponding `vVERSION` tag in the source repository. Check the tagged file is publicly accessible when preparing the release.

Keep `CHAATHANS_RELEASE_CHANNEL` set to the same configuration when you sign the update manifest. Choose the finished artifact for the target.

| Target | Artifact passed to the signer |
| --- | --- |
| macOS | `Chaathans-darwin-ARCH-VERSION.zip` |
| Windows Squirrel | `Chaathans-VERSION-full.nupkg` |
| Linux AppImage | `Chaathans-VERSION-ARCH.AppImage` |

The signer checks that the private key matches the configured public key and writes a new manifest with the release notes, byte count, SHA-256 digest and signature. Point both URLs at HTTPS endpoints that return the requested bytes directly. The updater rejects HTTP redirects. Verify the byte counts and hashes against the files you intend to distribute, then test an upgrade from the previous installed version on each target.

```sh
node desktop/scripts/release-manifest.cjs PLATFORM ARCH VERSION ARTIFACT HTTPS_URL NOTES_FILE PRIVATE_KEY_FILE OUTPUT_FILE
```

If a release cannot start, quit all hosts, keep a copy of the full data directory, and restore a compatible executable together with its database backup. The updater records the backup path in the desktop profile's `updates/settings.json`. For recovery testing, copy the backup to a fresh directory as `workspace.sqlite3`, copy the corresponding `artifacts` directory, and start the compatible app with `CHAATHANS_DATA_DIR` pointed there. This keeps the failed workspace available for investigation.

The unit tests exercise signed metadata, damaged downloads, retries, queue draining and the platform handoff with a temporary key and fixture artifacts. Certifying a public update requires a real older install, signing identity, hosted release and successful upgrade on the target OS. [Electron updater](https://www.electronjs.org/docs/latest/api/auto-updater)
