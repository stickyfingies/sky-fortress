FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl bzip2 python3 python3-aiohttp xvfb x11vnc novnc xdotool \
    libsdl2-2.0-0 libsdl2-image-2.0-0 libsdl2-mixer-2.0-0 libgl1 libglu1-mesa \
    libgtk-3-0 libopenal1 libasound2t64 libpulse0 x11-utils \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/df
RUN curl -fL --retry 3 https://bay12games.com/dwarves/df_53_16_linux.tar.bz2 -o /tmp/df.tar.bz2 \
    && echo '2f9c0134b2465cccb705b8d3e322cdff07df7374ffbfafffe8f982f2ef7e7e7d  /tmp/df.tar.bz2' | sha256sum -c - \
    && tar -xjf /tmp/df.tar.bz2 && rm /tmp/df.tar.bz2 \
    && mkdir -p prefs userdata \
    && sed -e 's/\[WINDOWED:NO\]/[WINDOWED:YES]/' -e 's/\[WINDOWEDX:1200\]/[WINDOWEDX:1280]/' -e 's/\[WINDOWEDY:800\]/[WINDOWEDY:800]/' -e 's/\[SOUND:YES\]/[SOUND:NO]/' data/init/init_default.txt > prefs/init.txt \
    && cp data/init/d_init_default.txt prefs/d_init.txt
# DFHack is version-locked to DF: bump both together, or DF will not start.
# It provides the only safe way to ask a running DF to save.
RUN curl -fL --retry 3 https://github.com/DFHack/dfhack/releases/download/53.16-r1.1/dfhack-53.16-r1.1-Linux-64bit.tar.bz2 -o /tmp/dfhack.tar.bz2 \
    && echo '87e041a3e9d260fd9295170182a90eb27ea3c92f05471e4e65259b32f7cb0204  /tmp/dfhack.tar.bz2' | sha256sum -c - \
    && tar -xjf /tmp/dfhack.tar.bz2 && rm /tmp/dfhack.tar.bz2 \
    && useradd --create-home --uid 1001 dwarf
# The executive core: dfk's Lua, its blueprints, and the dfeval bridge.
COPY container /app
COPY container/dfhack/scripts /opt/df/dfhack-config/scripts
COPY container/dfhack/blueprints /opt/df/dfhack-config/blueprints
# Ownership. This used to be a blanket `chown -R dwarf:dwarf /opt/df`, which
# handed the game's uid the whole DFHack tree - including the stock scripts that
# dfkit calls. Root owns the tree now; `dwarf` owns only what DF actually writes,
# which was established by running DF and looking rather than by guessing:
# the logs, userdata/, prefs/, and dfhack-config/ - DFHack populates init/,
# blueprints/ and stonesense/ there on first run and cannot be made read-only.
#
# That last one is why ownership alone does not reproduce the /opt invariant:
# write on dfhack-config/ means `dwarf` can unlink dfhack-config/scripts/ no
# matter who owns it. Closing that needs the AGENT to run as a different uid
# from the GAME, which arrives with the agent itself. See EXECUTIVE-CORE.md 2.4.
RUN chown -R root:root /opt/df     && chown -R dwarf:dwarf /opt/df/userdata /opt/df/prefs /opt/df/dfhack-config     && install -o dwarf -g dwarf -d /opt/df/harness     && for f in stdout.log stderr.log gamelog.txt errorlog.txt; do          install -o dwarf -g dwarf /dev/null "/opt/df/$f"; done     && ln -s /app/dfkit/dfk /usr/local/bin/dfk
USER dwarf
# DF loads DFHack itself via dfhooks_dfhack.ini, so ./dwarfort stays the entry
# point and its exit code still means what it did. LD_LIBRARY_PATH lets it find
# libdfhooks.so; there is no terminal in this image for the DFHack console.
ENV DISPLAY=:99 SDL_AUDIODRIVER=dummy LIBGL_ALWAYS_SOFTWARE=1 PYTHONUNBUFFERED=1 \
    LD_LIBRARY_PATH=/opt/df DFHACK_DISABLE_CONSOLE=1 LC_ALL=C
# DF stores saves under the XDG data directory, not the install directory. Pin
# it inside /opt/df so the save location is explicit and backed up; without
# this DF writes to $HOME and every snapshot is silently empty.
ENV XDG_DATA_HOME=/opt/df/userdata
# dfk and saves.py both resolve their paths from this one variable.
ENV DF_ROOT=/opt/df
EXPOSE 8080
CMD ["python3", "/app/server.py"]
