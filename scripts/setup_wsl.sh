#!/usr/bin/env bash
# Reproducible x86-64 Linux / WSL2 setup for RattleBench.
# Installs Rust (stable), Go (into a project-owned directory), Bazelisk, and an
# isolated, SHA-256-verified copy of prebuilt Rattle binaries from suryarajendhran/rattle-builds.
# Never deletes pre-existing unknown directories or mismatched Git checkouts.
set -euo pipefail

TOOLS_DIR="${RATTLEBENCH_TOOLS_DIR:-$HOME/.rattlebench-tools}"
ISO_DIR="${RATTLEBENCH_RATTLE_DIR:-$HOME/rattle-isolated}"
COMMIT="3237c1496bb7566637d2bacf51c67d8c984d4e56"
TAG="rattle-3237c1496"
BASE_URL="https://github.com/suryarajendhran/rattle-builds/releases/download/${TAG}"

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/rattlebench_setup_XXXXXX")"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

mkdir -p "$TOOLS_DIR/bin"

# Rust (reuse existing rustc on PATH or in ~/.cargo/bin)
if [ ! -x "$HOME/.cargo/bin/rustc" ] && ! command -v rustc >/dev/null 2>&1; then
  echo "==> Installing Rust via rustup..."
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --no-modify-path
fi
export PATH="$TOOLS_DIR/bin:$HOME/.cargo/bin:$HOME/.local/bin:$PATH"

# Go (reuse existing go on PATH; otherwise install into a versioned project-owned dir)
if ! command -v go >/dev/null 2>&1; then
  GO_VER=$(curl -fsSL https://go.dev/VERSION?m=text | head -n 1)
  GO_DEST="$TOOLS_DIR/go/$GO_VER"
  if [ -e "$GO_DEST" ]; then
    echo "ERROR: $GO_DEST already exists; refusing to overwrite an existing Go directory." >&2
    exit 1
  fi
  echo "==> Installing $GO_VER into $GO_DEST..."
  curl -fsSL "https://go.dev/dl/${GO_VER}.linux-amd64.tar.gz" -o "$TMP_DIR/go.tar.gz"
  mkdir -p "$TMP_DIR/go-extract" "$TOOLS_DIR/go"
  tar -C "$TMP_DIR/go-extract" -xzf "$TMP_DIR/go.tar.gz"
  mv "$TMP_DIR/go-extract/go" "$GO_DEST"
  ln -sf "$GO_DEST/bin/go" "$TOOLS_DIR/bin/go"
  ln -sf "$GO_DEST/bin/gofmt" "$TOOLS_DIR/bin/gofmt"
fi

# Bazelisk (project-owned bin dir; never overwrites an existing bazel on PATH)
if ! command -v bazel >/dev/null 2>&1; then
  echo "==> Installing Bazelisk as $TOOLS_DIR/bin/bazel..."
  curl -fsSL "https://github.com/bazelbuild/bazelisk/releases/latest/download/bazelisk-linux-amd64" -o "$TOOLS_DIR/bin/bazel"
  chmod +x "$TOOLS_DIR/bin/bazel"
fi

# Isolated Rattle checkout pinned to exact commit
mkdir -p "$ISO_DIR/downloads"
RATTLE_CHECKOUT="$ISO_DIR/rattle"
if [ -e "$RATTLE_CHECKOUT" ]; then
  if [ ! -d "$RATTLE_CHECKOUT/.git" ]; then
    echo "ERROR: $RATTLE_CHECKOUT exists but is not a Git repository; refusing to modify it." >&2
    exit 1
  fi
  EXISTING_COMMIT="$(git -C "$RATTLE_CHECKOUT" rev-parse HEAD)"
  if [ "$EXISTING_COMMIT" != "$COMMIT" ]; then
    echo "ERROR: $RATTLE_CHECKOUT is at commit $EXISTING_COMMIT, expected $COMMIT; refusing to overwrite." >&2
    exit 1
  fi
else
  mkdir -p "$RATTLE_CHECKOUT"
  (
    cd "$RATTLE_CHECKOUT"
    git init -q
    git remote add origin https://github.com/anthropics/rattle.git
    git fetch --depth 1 origin "$COMMIT"
    git checkout -q FETCH_HEAD
  )
fi

cd "$ISO_DIR/downloads"
curl -fsSL --retry 3 "$BASE_URL/SHA256SUMS" -o "$TMP_DIR/SHA256SUMS"
[ -f rattle-x86_64-unknown-linux-musl.tar.gz ] || curl -fL --retry 3 -sS "$BASE_URL/rattle-x86_64-unknown-linux-musl.tar.gz" -o rattle-x86_64-unknown-linux-musl.tar.gz
[ -f checked.tar.gz ] || curl -fL --retry 3 -sS "$BASE_URL/checked.tar.gz" -o checked.tar.gz

cat > "$TMP_DIR/expected.sums" <<'SUMEOF'
509ed75e6e466a3a7220822d75ddd119bac5bd3feea1ca69dd84c620b00d9859  rattle-x86_64-unknown-linux-musl.tar.gz
5e7eba556b6e8ea40790132df99c77328b25a58ea0beb02f2bbf1f9613d0f785  checked.tar.gz
SUMEOF
sha256sum -c "$TMP_DIR/expected.sums"

mkdir -p "$TMP_DIR/extracted"
tar -xzf rattle-x86_64-unknown-linux-musl.tar.gz -C "$TMP_DIR/extracted"
cd "$TMP_DIR/extracted/rattle-x86_64-unknown-linux-musl"
cat > "$TMP_DIR/bin.sums" <<'BINEOF'
f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0  rattle
d0c5009a2caf3a12c0257a93821281ee17e197efe77560d6b2658cbfbcccb6fe  antt
7709d3742e266f46716e9cf932f2281bdfcc743c7c82d41d82c4ab55b2328a17  antt-core
BINEOF
sha256sum -c "$TMP_DIR/bin.sums"

mkdir -p "$RATTLE_CHECKOUT/rattle/build" "$RATTLE_CHECKOUT/antt/bin"
install -m 755 rattle "$RATTLE_CHECKOUT/rattle/build/rattle"
install -m 755 antt "$RATTLE_CHECKOUT/antt/bin/antt"
install -m 755 antt-core "$RATTLE_CHECKOUT/antt/bin/antt-core"

# Only replace notices/checked inside the verified pinned Rattle checkout via fresh temp extract
if [ ! -d "$RATTLE_CHECKOUT/rattle/build/notices" ]; then
  cp -r notices "$RATTLE_CHECKOUT/rattle/build/notices"
fi
if [ ! -d "$RATTLE_CHECKOUT/rattle/build/checked" ]; then
  mkdir -p "$TMP_DIR/checked-extract"
  tar -xzf "$ISO_DIR/downloads/checked.tar.gz" -C "$TMP_DIR/checked-extract"
  mv "$TMP_DIR/checked-extract/checked" "$RATTLE_CHECKOUT/rattle/build/checked"
fi

echo "==> Building Rattle stdlib code artifacts (.rti/.rts/.rtb)..."
cd "$RATTLE_CHECKOUT/rattle"
bazel build --define checked=take --output_groups=code //library/{core,os,access,heap,global,alloc,std}
echo "==> Setup complete. Add $TOOLS_DIR/bin to PATH if Go or Bazel were installed there."
