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

Desktop builds from the release workflow check GitHub’s latest public release. Under **Settings → Updates**, users can download the installer for their platform. Chaathans verifies GitHub’s SHA-256 digest and shows the file in the system file manager. Users choose when to install it. When the app cannot select a compatible file, it links to that version’s release page. A Microsoft Store installation gets its updates from the Store.

Python hosts check the stable version on PyPI. After promotion, verify that `chaathans upgrade --check` and the desktop check agree on the version. See [upgrading a Python installation](FEATURES.md#upgrade-a-python-installation) for the first upgrade from 0.1.0.

Publishing the GitHub Release makes its files available to these checks. The free workflow needs no separate update server or update signing key. [Desktop update channels](https://github.com/adarshdigievo/chaathans/blob/main/desktop/README.md#release-channels)

### Microsoft Store identity

The default MSIX uses a local identity. To prepare a Store package, copy the identity fields from **Partner Center → Product management → Product identity** to these GitHub repository variables before running the native build. Enter all three values exactly as Microsoft lists them.

| Repository variable | Partner Center field |
| --- | --- |
| `CHAATHANS_MSIX_IDENTITY_NAME` | Package/Identity/Name |
| `CHAATHANS_MSIX_PUBLISHER` | Package/Identity/Publisher |
| `CHAATHANS_MSIX_PUBLISHER_DISPLAY_NAME` | Package/Properties/PublisherDisplayName |

The Store package version for Chaathans `X.Y.Z` is `(X+1).Y.Z.0`. For example, `0.1.0` produces `1.1.0.0`. This keeps upgrades in order and satisfies Microsoft's version rules. Store submission is a separate manual step. Microsoft signs the package after certification. [Microsoft package requirements](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msix/app-package-requirements)
