# Releasing Chaathans

Pushing the repository to GitHub for the first time runs CI and leaves both GitHub Releases and PyPI empty. To test installers before release day, run **Actions → Verify native packages → Run workflow**. Download its artifacts from the run.

## One-time setup

1. Create `adarshdigievo/chaathans` on GitHub with `main` as its default branch and GitHub Actions enabled. Use a public repository for free standard GitHub-hosted runners. [GitHub runner plans](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#standard-github-hosted-runners-for-public-repositories)
2. In the repository’s **Settings → Environments**, create an environment named `pypi`. If you restrict deployment refs, allow the `main` branch and release tags matching `v*`.
3. Sign in to PyPI and add a pending GitHub publisher using the fields below. PyPI creates the project on the first successful upload. The pending publisher does not reserve the name. [PyPI account publishing settings](https://pypi.org/manage/account/publishing/) · [PyPI guide](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)

| PyPI field | Value |
| --- | --- |
| PyPI project name | `chaathans` |
| GitHub owner | `adarshdigievo` |
| Repository | `chaathans` |
| Workflow filename | `release.yml` |
| Environment | `pypi` |

The publishing job exchanges a GitHub identity token for a short-lived PyPI credential. You do not need a PyPI API token in GitHub secrets.

GitHub decides who can trigger that publisher. Give trusted maintainers permission to merge to `main` and create `v*` tags. If you use repository rulesets, protect those refs and allow the release workflow to create new version tags.

## Cut a release

For the first release at the existing version, push a tag such as `v0.1.0` **when you want to publish**. The tag must point to a commit on `main`. Chaathans checks the commit’s version before building.

For the next release, update the Python and desktop versions together. For example, run these commands from the repository root, review the four changed manifests and lockfiles, then merge them into `main` when ready.

```sh
uv version 0.1.1 --no-sync
npm --prefix desktop version 0.1.1 --no-git-tag-version
npm run check:metadata --prefix desktop
```

A version increase on `main` starts the same release process and creates the matching tag after checks pass. An ordinary push runs CI. Use three numeric components for stable versions, such as `0.1.1`.

The release workflow runs CI and the native builds against the selected commit. It stages the desktop files, wheel, source archive and `SHA256SUMS` in a draft GitHub Release. It publishes the Python distributions through PyPI Trusted Publishing, checks their hashes against PyPI, then makes the GitHub Release public. For a failed release, inspect the failed job and rerun it from Actions. Keep the draft and its assets in place so retries can use the tested files.

After publication, the desktop downloads appear on GitHub Releases. For the headless app, users can run `uv tool install chaathans`. [GitHub Releases](https://github.com/adarshdigievo/chaathans/releases)

## Qualify isolated PR execution

Run `CHAATHANS_TEST_REVIEW_WORKER=1 uv run pytest tests/test_review_worker.py` on a Mac with Apple virtualization and on Linux with a local Docker engine. On Mac, test first-time setup and a second review from the packaged app with Docker and Lima absent from PATH. Verify the bundled helper signature and its virtualization entitlement. Use a public PR to verify that the selected model can read the source, run the project tests, and return a pending local draft. On Windows x64, qualify the Linux-container connection and native agent sign-in on a Windows host before removing the experimental label.

After editing the native helper, run `sh src/chaathans/mac_vm/build.sh` on a Mac to refresh the universal executable shipped in Python distributions. The desktop build compiles its own copy.

## Desktop signing and updates

| Platform | What users get |
| --- | --- |
| macOS, Apple Silicon and Intel | Each processor gets its own ad hoc signed app in a DMG or ZIP. macOS may require users to approve a downloaded app in **Privacy & Security**. These builds carry no Apple notarization ticket. |
| Windows, x64 (alpha) | A Setup executable for direct installation and an unsigned MSIX. Windows may warn about the unsigned Setup executable. Direct MSIX installation normally requires a signature trusted by the machine. |
| Linux, x64 and ARM64 (alpha) | A Debian package, AppImage and portable ZIP for each architecture. |

Desktop builds check GitHub’s latest stable release. **Settings → Updates** offers **Update and restart** on eligible Macs, Windows Squirrel installations and user-owned Linux AppImages configured with the public key below. Publish the Windows `Chaathans-VERSION-full.nupkg` alongside Setup so existing Squirrel installations can update. The app verifies GitHub’s SHA-256 digest, waits for active work and backs up the workspace before restarting.

Other direct installations can save a verified installer or open the release page. Microsoft Store installations update through the Store. Older versions without these controls require one manual installation of a build that includes them.

Python hosts check the stable version on PyPI. After promotion, verify that `chaathans upgrade --check` and the desktop check agree on the version. See [upgrading a Python installation](FEATURES.md#upgrade-a-python-installation) for the first upgrade from 0.1.0.

### Enable signed desktop updates

The release workflow uses one Ed25519 pair for all three platforms. Windows and Linux verify a detached signature over the exact package name and SHA-256 digest. The name includes the version and identifies the platform and architecture. This check uses the public key embedded at build time. It runs before the app fetches the package. The app also verifies the downloaded bytes before installation.

[Sparkle](https://sparkle-project.org/) verifies Mac update ZIPs with the same key. It runs inside the distributed app and uses the files on GitHub Releases. No paid Apple account or separate update server is required. This signature does not provide Apple notarization. macOS can still ask users to approve the initial install.

1. Generate one key pair on a trusted machine with `node desktop/scripts/sign-mac-update.cjs generate "$HOME/chaathans-sparkle.pem"`. Keep a secure backup of the private file outside the checkout. The command prints only the public key.
2. In **Settings → Secrets and variables → Actions**, add the private PEM file contents, including the header and footer, as the secret `CHAATHANS_SPARKLE_PRIVATE_KEY`. Set the repository variable `CHAATHANS_SPARKLE_PUBLIC_KEY` to the printed value. Protect the release refs and restrict who can change workflows.
3. Run **Verify native packages** with GitHub updates enabled. Each build embeds the public key. The native tests use disposable pairs and exercise both rejection and relaunch. Only the release signing step receives the private key. A missing or mismatched secret stops a configured release.
4. Publish the first build with the public key and have users install it once. Keep the same key for subsequent releases. Check that the two Mac ZIPs, Windows full Squirrel package and both Linux AppImages each have a matching `.sig` entry in the release and `SHA256SUMS`. Replacing a lost key requires a fresh manual install.

Without the public variable or matching signature files, direct installs offer manual downloads. Windows and Linux check the signature before downloading the package. Sparkle verifies the Mac ZIP after the workspace backup and before extraction. A failed check leaves the installed app in place. See [desktop update channels](../desktop/README.md#release-channels) for local builds and other signing options.

### Microsoft Store identity

The default MSIX uses a local identity. To prepare a Store package, copy the identity fields from **Partner Center → Product management → Product identity** to these GitHub repository variables before running the native build. Enter all three values exactly as Microsoft lists them.

| Repository variable | Partner Center field |
| --- | --- |
| `CHAATHANS_MSIX_IDENTITY_NAME` | Package/Identity/Name |
| `CHAATHANS_MSIX_PUBLISHER` | Package/Identity/Publisher |
| `CHAATHANS_MSIX_PUBLISHER_DISPLAY_NAME` | Package/Properties/PublisherDisplayName |

The Store package version for Chaathans `X.Y.Z` is `(X+1).Y.Z.0`. For example, `0.1.0` produces `1.1.0.0`. This keeps upgrades in order and satisfies Microsoft's version rules. Store submission is a separate manual step. Microsoft signs the package after certification. [Microsoft package requirements](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msix/app-package-requirements)
