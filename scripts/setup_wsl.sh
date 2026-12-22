#!/usr/bin/env bash
# x86-64 Linux / WSL2 setup for RattleBench.
#
# SECURITY WARNING:
#   This script downloads and executes third-party software. It keeps Rattle in
#   a separate directory (NOT a security sandbox). Everything installed or built
#   here runs with your full user-account access. Use a disposable VM without
#   credentials or personal files. You do NOT need this script to verify the
#   published benchmark results.
#
#   Prebuilt Rattle binaries from suryarajendhran/rattle-builds are unofficial,
#   lack GitHub/SLSA attestations, and are NOT independently verified by
#   RattleBench. They are disabled by default and require explicit opt-in via
#   --allow-unofficial-rattle-binaries.
#
# Official toolchain pins (verified 2026-12-22):
#   rustup-init 1.29.4 (installs rustc/cargo 1.100.1 via rustup verification)
#   Go go1.27.5 linux-amd64
#   Bazel 9.3.1 linux-x86_64 (direct download, SHA-256 verified before every run,
#     executed by absolute path; Bazelisk is no longer used)
set -euo pipefail

TOOLS_DIR="${RATTLEBENCH_TOOLS_DIR:-$HOME/.rattlebench-tools}"
ISO_DIR="${RATTLEBENCH_RATTLE_DIR:-$HOME/rattle-isolated}"
COMMIT="3237c1496bb7566637d2bacf51c67d8c984d4e56"
EXPECTED_ORIGIN="https://github.com/anthropics/rattle"
TAG="rattle-3237c1496"
BASE_URL="https://github.com/suryarajendhran/rattle-builds/releases/download/${TAG}"

RUST_TOOLCHAIN="1.100.1"
RUSTUP_VERSION="1.29.4"
RUSTUP_URL="https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/x86_64-unknown-linux-gnu/rustup-init"
RUSTUP_SHA256="dd881cd289f588cae10e098b675fe77e2dc66cba7246a2ef2381f33a0f363c13"

GO_VERSION="go1.27.5"
GO_URL="https://go.dev/dl/${GO_VERSION}.linux-amd64.tar.gz"
GO_SHA256="174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91"

BAZEL_VERSION="9.3.1"
BAZEL_URL="https://releases.bazel.build/${BAZEL_VERSION}/release/bazel-${BAZEL_VERSION}-linux-x86_64"
BAZEL_SHA256="7f775b54bbec487efaf0f49ccda1d2ed02cd34f582edfdd6aeeec76e39ef585c"

RATTLE_ARCHIVE="rattle-x86_64-unknown-linux-musl.tar.gz"
RATTLE_ARCHIVE_SHA256="509ed75e6e466a3a7220822d75ddd119bac5bd3feea1ca69dd84c620b00d9859"
CHECKED_ARCHIVE="checked.tar.gz"
CHECKED_ARCHIVE_SHA256="5e7eba556b6e8ea40790132df99c77328b25a58ea0beb02f2bbf1f9613d0f785"
RATTLE_BIN_SHA256="f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0"
ANTT_BIN_SHA256="d0c5009a2caf3a12c0257a93821281ee17e197efe77560d6b2658cbfbcccb6fe"
ANTT_CORE_BIN_SHA256="7709d3742e266f46716e9cf932f2281bdfcc743c7c82d41d82c4ab55b2328a17"

YES=0
ALLOW_UNOFFICIAL=0
SKIP_RATTLE_BINARIES=0
REPLACE_BINARIES=0
ALLOW_VERSION_MISMATCH=0
SKIP_PREFLIGHT=0

usage() {
  cat <<'EOF'
Usage: bash scripts/setup_wsl.sh [options]

Options:
  --yes                               Confirm interactive risk prompt without waiting on TTY.
  --allow-unofficial-rattle-binaries  Explicitly opt in to downloading unofficial prebuilt Rattle
                                      binaries from suryarajendhran/rattle-builds (unattested;
                                      described by the builder as unmodified and reproducible, not
                                      independently verified by RattleBench).
  --skip-rattle-binaries              Install pinned Rust, Go, Bazel, and the pinned Rattle
                                      source checkout only (build Rattle from source yourself).
  --replace-binaries                  Allow replacing existing compiler binaries whose SHA-256
                                      differs (saves a timestamped .bak copy first).
  --allow-version-mismatch            Allow reusing existing rustc/go on PATH with a different
                                      version than the pinned reference versions.
  --skip-preflight                    Skip architecture/AVX2/disk checks (intended for tests).
  -h, --help                          Show this help message and exit.
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --yes) YES=1; shift ;;
    --allow-unofficial-rattle-binaries) ALLOW_UNOFFICIAL=1; shift ;;
    --skip-rattle-binaries) SKIP_RATTLE_BINARIES=1; shift ;;
    --replace-binaries) REPLACE_BINARIES=1; shift ;;
    --allow-version-mismatch) ALLOW_VERSION_MISMATCH=1; shift ;;
    --skip-preflight) SKIP_PREFLIGHT=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [ "$ALLOW_UNOFFICIAL" -eq 1 ] && [ "$SKIP_RATTLE_BINARIES" -eq 1 ]; then
  echo "ERROR: Cannot combine --allow-unofficial-rattle-binaries and --skip-rattle-binaries." >&2
  exit 2
fi

cat <<'NOTICE'
===============================================================================
RattleBench Toolchain Setup Notice
-------------------------------------------------------------------------------
This script downloads and runs third-party software. It keeps Rattle in a
separate directory (not a security sandbox) with your full user-account access.
Use a disposable VM without credentials or personal files.
You do not need this step to verify the published benchmark results.
===============================================================================
NOTICE

if [ "$ALLOW_UNOFFICIAL" -eq 1 ]; then
  echo "NOTE: --allow-unofficial-rattle-binaries is enabled."
  echo "      Binaries from suryarajendhran/rattle-builds lack attestations and"
  echo "      have not been independently verified by RattleBench."
elif [ "$SKIP_RATTLE_BINARIES" -eq 1 ]; then
  echo "NOTE: --skip-rattle-binaries is enabled. Prebuilt Rattle binaries will NOT be downloaded."
else
  cat <<'OPTIN' >&2
Refusing to download unofficial third-party Rattle binaries without explicit opt-in.

Choose one of:
  1. Source build (no third-party compiler binaries):
       bash scripts/setup_wsl.sh --skip-rattle-binaries --yes
     Then follow the full source-build steps printed at the end (and in REPRODUCIBILITY.md).
  2. Explicit opt-in to unofficial prebuilt binaries (suryarajendhran/rattle-builds):
       bash scripts/setup_wsl.sh --allow-unofficial-rattle-binaries --yes

See SECURITY.md and REPRODUCIBILITY.md for provenance details and limitations.
OPTIN
  exit 1
fi

if [ "$YES" -ne 1 ]; then
  if [ ! -t 0 ]; then
    echo "ERROR: Refusing non-interactive install without --yes." >&2
    exit 1
  fi
  printf "Continue? [y/N]: "
  read -r reply
  case "$reply" in
    y|Y|yes|YES) ;;
    *)
      echo "Aborted by user."
      exit 1
      ;;
  esac
fi

verify_sha256() {
  local file_path="$1"
  local expected="$2"
  local actual
  actual="$(sha256sum "$file_path" | awk '{print $1}')"
  if [ "$actual" != "$expected" ]; then
    echo "ERROR: SHA-256 mismatch for $file_path" >&2
    echo "  expected: $expected" >&2
    echo "  actual:   $actual" >&2
    return 1
  fi
  return 0
}

download_verified() {
  local url="$1"
  local dest="$2"
  local expected="$3"
  local partial="${dest}.partial"

  if [ -f "$dest" ]; then
    if verify_sha256 "$dest" "$expected" >/dev/null 2>&1; then
      echo "==> Using verified cached file: $dest"
      return 0
    fi
    echo "ERROR: Existing file $dest failed SHA-256 verification (expected $expected)." >&2
    echo "       Remove or inspect it before retrying." >&2
    return 1
  fi

  rm -f "$partial"
  curl --proto '=https' --proto-redir '=https' --tlsv1.2 -fL --retry 3 -sS "$url" -o "$partial"
  if ! verify_sha256 "$partial" "$expected"; then
    rm -f "$partial"
    echo "ERROR: Removed unverified partial download $partial (expected SHA-256 $expected)." >&2
    return 1
  fi
  mv -f "$partial" "$dest"
}

check_version_regex() {
  local label="$1"
  local actual="$2"
  local regex="$3"
  local expected_desc="$4"
  if ! [[ "$actual" =~ $regex ]]; then
    if [ "$ALLOW_VERSION_MISMATCH" -eq 1 ]; then
      echo "WARNING: Reusing $label version '$actual' (expected exact '$expected_desc')." >&2
    else
      echo "ERROR: Existing $label version '$actual' does not match pinned '$expected_desc'." >&2
      echo "       Install the pinned version or pass --allow-version-mismatch." >&2
      exit 1
    fi
  fi
}

check_binary_target() {
  local dest="$1"
  local expected="$2"
  if [ -e "$dest" ]; then
    if [ ! -f "$dest" ] || [ -L "$dest" ]; then
      echo "ERROR: $dest exists and is not a regular file; refusing to replace it." >&2
      return 1
    fi
    local existing_sha
    existing_sha="$(sha256sum "$dest" | awk '{print $1}')"
    if [ "$existing_sha" = "$expected" ]; then
      return 0
    fi
    if [ "$REPLACE_BINARIES" -ne 1 ]; then
      echo "ERROR: $dest already exists with a different SHA-256 ($existing_sha)." >&2
      echo "       Refusing to overwrite a custom or source-built binary." >&2
      echo "       Pass --replace-binaries to back it up and replace it." >&2
      return 1
    fi
  fi
  return 0
}

install_binary_safe() {
  local src="$1"
  local dest="$2"
  local expected="$3"

  verify_sha256 "$src" "$expected"
  check_binary_target "$dest" "$expected"
  if [ -e "$dest" ]; then
    local existing_sha
    existing_sha="$(sha256sum "$dest" | awk '{print $1}')"
    if [ "$existing_sha" = "$expected" ]; then
      echo "==> $dest already matches expected SHA-256; skipping."
      return 0
    fi
    local stamp backup_dir backup
    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    backup_dir="$ISO_DIR/backups"
    mkdir -p "$backup_dir"
    backup="${backup_dir}/$(basename "$dest").bak.${stamp}"
    if [ -e "$backup" ]; then
      backup="${backup}.$$"
    fi
    cp -p "$dest" "$backup"
    echo "==> Backed up existing binary to $backup"
  fi
  install -m 755 "$src" "$dest"
}

check_checkout_clean() {
  local checkout="$1"
  local unexpected=""
  local line path
  while IFS= read -r line; do
    [ -z "$line" ] && continue
    # porcelain -uall format: "XY path"
    path="${line:3}"
    case "$line" in
      "?? antt/bin/antt"|"?? antt/bin/antt-core")
        # Known installer outputs under upstream's unignored antt/bin/
        ;;
      *)
        unexpected="${unexpected}  ${line}"$'\n'
        ;;
    esac
  done < <(git -C "$checkout" status --porcelain -uall)
  if [ -n "$unexpected" ]; then
    echo "ERROR: $checkout has modified or unexpected untracked files; refusing to reuse:" >&2
    printf "%s" "$unexpected" >&2
    exit 1
  fi
}

# Preflight checks before any download or write
for cmd in curl git tar sha256sum df awk gcc g++; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: Required command not found: $cmd" >&2
    exit 1
  fi
done

if [ "$SKIP_PREFLIGHT" -ne 1 ]; then
  ARCH="$(uname -m)"
  if [ "$ARCH" != "x86_64" ]; then
    echo "ERROR: Unsupported architecture '$ARCH'; x86_64 is required." >&2
    exit 1
  fi
  if [ -r /proc/cpuinfo ] && ! grep -qw avx2 /proc/cpuinfo; then
    echo "ERROR: CPU does not advertise AVX2 (x86-64-v3 prerequisite)." >&2
    exit 1
  fi
  mkdir -p "$HOME"
  FREE_KB="$(df -Pk "$HOME" | awk 'NR==2 {print $4}')"
  if [ -n "$FREE_KB" ] && [ "$FREE_KB" -lt 3145728 ]; then
    echo "ERROR: At least 3 GiB free disk space required under $HOME (found ${FREE_KB} KiB)." >&2
    exit 1
  fi
fi

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/rattlebench_setup_XXXXXX")"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

mkdir -p "$TOOLS_DIR/bin"
export PATH="$TOOLS_DIR/bin:$HOME/.cargo/bin:$HOME/.local/bin:$PATH"

# Rust (exact version match if already installed; otherwise pinned rustup + 1.100.1)
# Note: rustup itself fetches the 1.100.1 toolchain using rustup's own verification;
# the toolchain archive hash is not pinned in this repository.
if [ -x "$HOME/.cargo/bin/rustc" ] || command -v rustc >/dev/null 2>&1; then
  EXISTING_RUSTC="$(rustc --version)"
  check_version_regex "rustc" "$EXISTING_RUSTC" '^rustc 1\.100\.1([ +-]|$)' "$RUST_TOOLCHAIN"
  echo "==> Reusing $EXISTING_RUSTC"
else
  echo "==> Installing pinned rustup ${RUSTUP_VERSION} and Rust ${RUST_TOOLCHAIN}..."
  download_verified "$RUSTUP_URL" "$TMP_DIR/rustup-init" "$RUSTUP_SHA256"
  chmod +x "$TMP_DIR/rustup-init"
  "$TMP_DIR/rustup-init" -y --default-toolchain "$RUST_TOOLCHAIN" --profile minimal --no-modify-path
fi

# Go (exact version match if already installed; otherwise pinned tarball in versioned dir)
if command -v go >/dev/null 2>&1; then
  EXISTING_GO="$(go version)"
  check_version_regex "go" "$EXISTING_GO" '^go version go1\.27\.5([ +-]|$)' "$GO_VERSION"
  echo "==> Reusing $EXISTING_GO"
else
  GO_DEST="$TOOLS_DIR/go/$GO_VERSION"
  if [ -e "$GO_DEST" ]; then
    echo "ERROR: $GO_DEST already exists; refusing to overwrite an existing Go directory." >&2
    exit 1
  fi
  echo "==> Installing pinned $GO_VERSION into $GO_DEST..."
  download_verified "$GO_URL" "$TMP_DIR/go.tar.gz" "$GO_SHA256"
  mkdir -p "$TMP_DIR/go-extract" "$TOOLS_DIR/go"
  tar -C "$TMP_DIR/go-extract" -xzf "$TMP_DIR/go.tar.gz"
  mv "$TMP_DIR/go-extract/go" "$GO_DEST"
  ln -sf "$GO_DEST/bin/go" "$TOOLS_DIR/bin/go"
  ln -sf "$GO_DEST/bin/gofmt" "$TOOLS_DIR/bin/gofmt"
fi

# Bazel (direct download into versioned project dir; NEVER uses Bazelisk or PATH bazel;
# SHA-256 verified on every run before executing by absolute path)
BAZEL_DIR="$TOOLS_DIR/bazel/$BAZEL_VERSION"
BAZEL_BIN="$BAZEL_DIR/bazel"
if [ -e "$BAZEL_BIN" ]; then
  if [ ! -f "$BAZEL_BIN" ] || [ -L "$BAZEL_BIN" ]; then
    echo "ERROR: $BAZEL_BIN exists and is not a regular file; refusing to use it." >&2
    exit 1
  fi
  if ! verify_sha256 "$BAZEL_BIN" "$BAZEL_SHA256"; then
    if [ "$REPLACE_BINARIES" -ne 1 ]; then
      echo "ERROR: Cached Bazel $BAZEL_BIN failed SHA-256 check; refusing to execute it." >&2
      echo "       Remove it or pass --replace-binaries to back it up and re-download." >&2
      exit 1
    fi
    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    backup="${BAZEL_BIN}.bak.${stamp}"
    cp -p "$BAZEL_BIN" "$backup"
    echo "==> Backed up unexpected Bazel binary to $backup"
    rm -f "$BAZEL_BIN"
  else
    echo "==> Reusing verified Bazel ${BAZEL_VERSION}: $BAZEL_BIN"
  fi
fi
if [ ! -e "$BAZEL_BIN" ]; then
  echo "==> Downloading pinned Bazel ${BAZEL_VERSION} directly (no Bazelisk)..."
  mkdir -p "$BAZEL_DIR"
  download_verified "$BAZEL_URL" "$BAZEL_BIN" "$BAZEL_SHA256"
  chmod 755 "$BAZEL_BIN"
fi
# Re-verify Bazel SHA-256 and exact version immediately before use
verify_sha256 "$BAZEL_BIN" "$BAZEL_SHA256"
BAZEL_VER_OUT="$("$BAZEL_BIN" --version)"
if ! [[ "$BAZEL_VER_OUT" =~ ^bazel\ 9\.3\.1([ +-]|$) ]]; then
  echo "ERROR: Bazel binary at $BAZEL_BIN reported unexpected version '$BAZEL_VER_OUT' (expected 'bazel ${BAZEL_VERSION}')." >&2
  exit 1
fi

# Separate-directory Rattle source checkout pinned to exact commit
mkdir -p "$ISO_DIR/downloads"
RATTLE_CHECKOUT="$ISO_DIR/rattle"
if [ -e "$RATTLE_CHECKOUT" ]; then
  if [ ! -d "$RATTLE_CHECKOUT/.git" ]; then
    echo "ERROR: $RATTLE_CHECKOUT exists but is not a Git repository; refusing to modify it." >&2
    exit 1
  fi
  ORIGIN_URL="$(git -C "$RATTLE_CHECKOUT" remote get-url origin 2>/dev/null || true)"
  ORIGIN_NORM="${ORIGIN_URL%.git}"
  if [ "$ORIGIN_NORM" != "$EXPECTED_ORIGIN" ]; then
    echo "ERROR: $RATTLE_CHECKOUT origin is '$ORIGIN_URL', expected '${EXPECTED_ORIGIN}.git'; refusing to reuse." >&2
    exit 1
  fi
  EXISTING_COMMIT="$(git -C "$RATTLE_CHECKOUT" rev-parse HEAD)"
  if [ "$EXISTING_COMMIT" != "$COMMIT" ]; then
    echo "ERROR: $RATTLE_CHECKOUT is at commit $EXISTING_COMMIT, expected $COMMIT; refusing to overwrite." >&2
    exit 1
  fi
  check_checkout_clean "$RATTLE_CHECKOUT"
  if [ -e "$RATTLE_CHECKOUT/user.bazelrc" ] || [ -e "$RATTLE_CHECKOUT/rattle/user.bazelrc" ]; then
    echo "ERROR: Found unexpected user.bazelrc inside $RATTLE_CHECKOUT; refusing to reuse." >&2
    exit 1
  fi
else
  mkdir -p "$RATTLE_CHECKOUT"
  (
    cd "$RATTLE_CHECKOUT"
    git init -q
    git remote add origin "${EXPECTED_ORIGIN}.git"
    git fetch --depth 1 origin "$COMMIT"
    git checkout -q FETCH_HEAD
  )
fi

if [ "$SKIP_RATTLE_BINARIES" -eq 1 ]; then
  cat <<EOF
==> Pinned toolchains and Rattle source checkout ready at $RATTLE_CHECKOUT.
    Verified Bazel ${BAZEL_VERSION} installed at: $BAZEL_BIN

Next steps to build Rattle from source (no third-party compiler binaries):
  1. (cd "$RATTLE_CHECKOUT/antt" && rustup target add x86_64-unknown-linux-musl)
     # Selects antt/rust-toolchain.toml (nightly-2026-08-15, fetched via rustup verification,
     # NOT the default 1.100.1 benchmark toolchain).
  2. cd "$RATTLE_CHECKOUT/rattle" && ./bootstrap.sh   # 4 to 6 hours on 12 cores, 32 GiB RAM, ~10 GB disk
     # Requires Bash >= 4.4, GNU coreutils >= 8.31, gcc, network access, and ../x86-model (in clone).
  3. cd "$RATTLE_CHECKOUT/rattle" && "$BAZEL_BIN" build --output_groups=code //library/{core,os,access,heap,global,alloc,std}
     # Defaults to --define checked=off (checks logic and stdlib proofs; no checked.tar.gz needed).
  4. "$BAZEL_BIN" shutdown || true
  5. Run benchmarks with --allow-custom-rattle (expected if hash differs from unofficial release):
       python3 run_benchmarks.py --allow-custom-rattle --reps 15 --warmups 3 --compile-reps 5 --cpu 0
EOF
  exit 0
fi

# Explicit opt-in path: download and verify unofficial prebuilt Rattle binaries
DOWNLOAD_DIR="$ISO_DIR/downloads"
download_verified "$BASE_URL/$RATTLE_ARCHIVE" "$DOWNLOAD_DIR/$RATTLE_ARCHIVE" "$RATTLE_ARCHIVE_SHA256"
download_verified "$BASE_URL/$CHECKED_ARCHIVE" "$DOWNLOAD_DIR/$CHECKED_ARCHIVE" "$CHECKED_ARCHIVE_SHA256"

mkdir -p "$TMP_DIR/extracted"
tar -xzf "$DOWNLOAD_DIR/$RATTLE_ARCHIVE" -C "$TMP_DIR/extracted"
BIN_STAGE="$TMP_DIR/extracted/rattle-x86_64-unknown-linux-musl"

# Preflight all three binary targets BEFORE modifying any of them (prevents mixed sets)
mkdir -p "$RATTLE_CHECKOUT/rattle/build" "$RATTLE_CHECKOUT/antt/bin"
check_binary_target "$RATTLE_CHECKOUT/rattle/build/rattle" "$RATTLE_BIN_SHA256"
check_binary_target "$RATTLE_CHECKOUT/antt/bin/antt" "$ANTT_BIN_SHA256"
check_binary_target "$RATTLE_CHECKOUT/antt/bin/antt-core" "$ANTT_CORE_BIN_SHA256"

install_binary_safe "$BIN_STAGE/rattle" "$RATTLE_CHECKOUT/rattle/build/rattle" "$RATTLE_BIN_SHA256"
install_binary_safe "$BIN_STAGE/antt" "$RATTLE_CHECKOUT/antt/bin/antt" "$ANTT_BIN_SHA256"
install_binary_safe "$BIN_STAGE/antt-core" "$RATTLE_CHECKOUT/antt/bin/antt-core" "$ANTT_CORE_BIN_SHA256"

# Extract notices and checked with hash stamps via temp dir + rename
NOTICES_DIR="$RATTLE_CHECKOUT/rattle/build/notices"
NOTICES_STAMP="$RATTLE_CHECKOUT/rattle/build/.notices.sha256"
if [ -e "$NOTICES_DIR" ]; then
  if [ ! -f "$NOTICES_STAMP" ] || [ "$(cat "$NOTICES_STAMP")" != "$RATTLE_ARCHIVE_SHA256" ]; then
    echo "ERROR: $NOTICES_DIR exists without a matching verification stamp; refusing to reuse." >&2
    exit 1
  fi
else
  mkdir -p "$TMP_DIR/notices-stage"
  cp -r "$BIN_STAGE/notices" "$TMP_DIR/notices-stage/notices"
  mv "$TMP_DIR/notices-stage/notices" "$NOTICES_DIR"
  printf "%s\n" "$RATTLE_ARCHIVE_SHA256" > "$NOTICES_STAMP"
fi

CHECKED_DIR="$RATTLE_CHECKOUT/rattle/build/checked"
CHECKED_STAMP="$RATTLE_CHECKOUT/rattle/build/.checked.sha256"
if [ -e "$CHECKED_DIR" ]; then
  if [ ! -f "$CHECKED_STAMP" ] || [ "$(cat "$CHECKED_STAMP")" != "$CHECKED_ARCHIVE_SHA256" ]; then
    echo "ERROR: $CHECKED_DIR exists without a matching verification stamp; refusing to reuse." >&2
    exit 1
  fi
else
  mkdir -p "$TMP_DIR/checked-extract"
  tar -xzf "$DOWNLOAD_DIR/$CHECKED_ARCHIVE" -C "$TMP_DIR/checked-extract"
  mv "$TMP_DIR/checked-extract/checked" "$CHECKED_DIR"
  printf "%s\n" "$CHECKED_ARCHIVE_SHA256" > "$CHECKED_STAMP"
fi

# Re-verify Bazel SHA-256 right before build invocation and execute strictly by absolute path
verify_sha256 "$BAZEL_BIN" "$BAZEL_SHA256"
echo "==> Building Rattle stdlib code artifacts (.rti/.rts/.rtb) with verified Bazel ${BAZEL_VERSION}..."
cd "$RATTLE_CHECKOUT/rattle"
"$BAZEL_BIN" build --define checked=take --output_groups=code //library/{core,os,access,heap,global,alloc,std}
"$BAZEL_BIN" shutdown || true
echo "==> Setup complete. Verified Bazel binary: $BAZEL_BIN"
echo "==> Add $TOOLS_DIR/bin to PATH if Go was installed there."
