FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl bzip2 python3 python3-aiohttp xvfb x11vnc novnc \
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
    && useradd --create-home --uid 1001 dwarf && chown -R dwarf:dwarf /opt/df
COPY container /app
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
EXPOSE 8080
CMD ["python3", "/app/server.py"]
