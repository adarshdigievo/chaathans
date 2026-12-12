# Contributing to Chaathans

The browser and desktop app use the same [React workspace](https://github.com/adarshdigievo/chaathans/tree/main/ui/src) and [Python service](../src/chaathans/). The [architecture guide](ARCHITECTURE.md) traces how a chat, watch or experiment runs. See the [desktop design notes](DESIGN.md) for layout, keyboard and accessibility conventions.

## Run a development build

Install Git, [uv](https://docs.astral.sh/uv/), Python 3.11 or later, Node.js 22 or later and npm. Run these commands from the repository root.

```sh
uv sync --locked
npm ci --prefix agents --ignore-scripts
npm ci --prefix ui
npm ci --prefix desktop
npm run build --prefix ui
```

- For the desktop app, run `npm start --prefix desktop`.
- For the browser, run `uv run --locked chaathans serve --data-dir ../chaathans-dev-data` to keep development data outside your checkout. Open the private URL from the terminal on the same computer.

Rebuild the UI after changing it. The Python service serves the built files in `src/chaathans/web/`. The browser tests use those same files.

## Test your changes

Start with the test that covers the behavior you changed. The [testing guide](TESTING.md) includes a sample project, manual checks for signed-in agents and instructions for testing isolated workspaces.

```sh
uv run --locked pytest -q
npm test --prefix desktop
cd ui
npx --no-install playwright install --only-shell chromium
npm test
```

You can point Playwright at an existing Chrome executable with `CHAATHANS_TEST_CHROME`. To run one group from the `ui` directory, use `npm test -- tests/workspace.spec.ts --grep "Side conversations"`. Each workspace test starts its own local service with disposable data.

When reporting a failure, include the operating system, the steps that reproduced it and the command you ran. Remove sign-in URLs, credentials and private project data from logs and screenshots.

## Check a package

From the repository root, build the UI first. Use an empty output directory so the installation check finds one wheel and one source archive.

```sh
npm run build --prefix ui
uv build --no-sources --out-dir dist
uv run --locked python desktop/scripts/check-headless.py --dist-dir dist
```

The check rebuilds the wheel from the source archive, installs it in a clean environment and verifies the running service and its web assets.

For native installers, use `npm run make --prefix desktop` on the target platform. Run `npm run smoke --prefix desktop` to test the packaged app. See [desktop packaging](https://github.com/adarshdigievo/chaathans/blob/main/desktop/README.md) for platform details and [releasing Chaathans](RELEASING.md) for signing and publishing.
