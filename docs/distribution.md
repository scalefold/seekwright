# Distribution

Pre-built binaries and container images for installing `seekwright`. For
container runtime details, see [`container.md`](container.md); for local stdio,
HTTP, and two-role Compose setups, see [`deploying.md`](deploying.md).

## Release artifacts and channels

Each release publishes the following artifacts:

| Artifact | Target | Channel |
| --- | --- | --- |
| `ghcr.io/scalefold/seekwright:<version>` (and `:latest`) | Linux `x86_64` container | GitHub Container Registry (`ghcr.io`) |
| `seekwright-linux-x86_64.tar.gz` | Linux `x86_64` native | GitHub Releases (static binary with no shared library dependencies) |
| `seekwright-macos-arm64.tar.gz` | macOS `arm64` native | GitHub Releases (Apple Silicon binary; requires Homebrew `gmp`) |
| `SHA256SUMS` | All release tarballs | GitHub Releases (SHA-256 digests for every tarball) |

## Downloading and verifying binaries

Download the archive for your platform along with `SHA256SUMS` from
[GitHub Releases](https://github.com/scalefold/seekwright/releases), verify the
checksum, and unpack the binary onto your `PATH`:

```bash
# Linux x86_64
curl -LO https://github.com/scalefold/seekwright/releases/latest/download/seekwright-linux-x86_64.tar.gz
curl -LO https://github.com/scalefold/seekwright/releases/latest/download/SHA256SUMS
sha256sum --ignore-missing -c SHA256SUMS
tar -xzf seekwright-linux-x86_64.tar.gz
```

On macOS (`arm64`), install `gmp` first and verify with `shasum`:

```bash
brew install gmp
curl -LO https://github.com/scalefold/seekwright/releases/latest/download/seekwright-macos-arm64.tar.gz
curl -LO https://github.com/scalefold/seekwright/releases/latest/download/SHA256SUMS
shasum -a 256 --ignore-missing -c SHA256SUMS
tar -xzf seekwright-macos-arm64.tar.gz
```

The macOS binary dynamically links Homebrew's `gmp` library and is ad-hoc
code-signed for Apple Silicon. The planned Homebrew tap formula declares
`depends_on "gmp"` and installs from the GitHub Release archive.

Out of scope for v1: Windows builds, `curl | sh` install scripts, and static
`libgmp` linking on macOS.

## Native binary vs. container

- **Local MCP client or CLI:** Running the native binary directly avoids
  container overhead. It runs no JavaScript or subprocesses, enforces
  in-process SSRF protection, and writes nothing to disk by default.
- **Shared or always-on server:** Use the container image (UID `10001`,
  `--read-only` root filesystem compatible, built-in `/healthz` check). When
  combining paid provider API keys with `fetch`, split the search and fetch
  roles as described in [`deploying.md`](deploying.md).
