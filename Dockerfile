# syntax=docker/dockerfile:1
# Multi-stage build for Cosmags (Rust bot + ffmpeg/whisper runtime).

############################
# Builder
############################
FROM rust:slim-bookworm AS builder
WORKDIR /app

# Native build dependencies:
#  - build-essential: C/C++ toolchain for ring / native crates
#  - cmake, clang, libclang-dev, pkg-config, libssl-dev: whisper.cpp / bindgen / ssl-sys
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        cmake \
        clang \
        libclang-dev \
        pkg-config \
        libssl-dev \
    && rm -rf /var/lib/apt/lists/*

# Cache dependency builds where possible by copying manifests first.
COPY Cargo.toml Cargo.lock ./
# The source is required for the actual build; copy it. (Dummy-src caching can
# be added later; correctness/simplicity first.)
COPY src ./src
COPY migrations ./migrations
COPY soul.md ./soul.md

RUN cargo build --release

############################
# Runtime
############################
FROM debian:bookworm-slim AS runtime
WORKDIR /app

# ffmpeg for voice/video frame extraction; ca-certificates for HTTPS; libssl3 runtime.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        ca-certificates \
        libssl3 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /app/target/release/cosmags /app/cosmags
COPY --from=builder /app/soul.md /app/soul.md

# Render injects PORT; the app also defaults to 10000 when unset.
ENV PORT=10000 \
    RUST_LOG=info

EXPOSE 10000

CMD ["./cosmags"]
