FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    QT_QPA_PLATFORM=offscreen \
    PYTHONUNBUFFERED=1

ARG ODA_DEB_URL="https://www.opendesign.com/guestfiles/get?filename=ODAFileConverter_QT6_lnxX64_11dll.deb"
ARG ODA_DEB_SHA256=""
ARG REQUIRE_ODA_SHA256="0"

# Install Python, Xvfb fallback, and Qt6 / OpenGL / XCB runtime libraries
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      python3 \
      xvfb \
      xauth \
      libgl1 \
      libglx0 \
      libopengl0 \
      libegl1 \
      libglib2.0-0 \
      libdbus-1-3 \
      libfontconfig1 \
      libfreetype6 \
      libx11-6 \
      libx11-xcb1 \
      libxcb1 \
      libxcb-cursor0 \
      libxcb-glx0 \
      libxcb-icccm4 \
      libxcb-image0 \
      libxcb-keysyms1 \
      libxcb-randr0 \
      libxcb-render0 \
      libxcb-render-util0 \
      libxcb-shape0 \
      libxcb-shm0 \
      libxcb-sync1 \
      libxcb-xfixes0 \
      libxcb-xinerama0 \
      libxcb-xkb1 \
      libxkbcommon0 \
      libxkbcommon-x11-0 \
      libxrender1 \
      libsm6 \
      libice6 \
      libxi6 \
      libnss3 \
      libgomp1 \
    && curl -fsSL -o /tmp/oda.deb "${ODA_DEB_URL}" \
    && if [ -n "${ODA_DEB_SHA256}" ]; then \
         echo "${ODA_DEB_SHA256}  /tmp/oda.deb" | sha256sum -c -; \
       elif [ "${REQUIRE_ODA_SHA256}" = "1" ]; then \
         echo "ERROR: REQUIRE_ODA_SHA256=1 but ODA_DEB_SHA256 is empty." >&2; exit 1; \
       else \
         echo "WARNING: ODA_DEB_SHA256 not set; skipping integrity verification of /tmp/oda.deb." >&2; \
       fi \
    && apt-get install -y --no-install-recommends /tmp/oda.deb \
    && rm -f /tmp/oda.deb \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -r -u 10001 -m -s /usr/sbin/nologin oda \
    && (command -v ODAFileConverter || ls -la /usr/bin/ODA* /opt/ODA* 2>/dev/null) \
    && (ODA_REAL=$(find /usr/bin/ODAFileConverter* /opt/ODAFileConverter* -type f -name ODAFileConverter 2>/dev/null | head -n1); \
        ODA_DIR=$(dirname "${ODA_REAL}"); \
        echo "Checking shared libraries for ${ODA_REAL} (dir=${ODA_DIR})"; \
        LD_LIBRARY_PATH="${ODA_DIR}:${LD_LIBRARY_PATH:-}" ldd "${ODA_REAL}" | grep "not found" || echo "No missing direct shared libraries")

WORKDIR /app
COPY --chown=oda:oda server.py /app/server.py
USER oda

EXPOSE 8080
CMD ["python3", "/app/server.py"]
