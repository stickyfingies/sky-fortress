FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl bzip2 xz-utils python3 python3-aiohttp xvfb x11vnc novnc xdotool sudo \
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
    && tar -xjf /tmp/dfhack.tar.bz2 && rm /tmp/dfhack.tar.bz2
# HEWN 1.05, the graphics pack. Baked into the vanilla modules rather than
# installed as a mod: a mod has to be switched on in DF's world-creation menu
# with nine vanilla modules switched off, and the player never sees that menu.
# Overwriting vanilla also reaches fortresses that already exist -- a 53.x save
# carries no raws, so a restored fort is drawn with whatever this install holds.
# That was checked by loading the tier-2 fixture, not assumed.
#
# Downloaded here and not committed, because HEWN states no licence.
#
# Where things go, per HEWN's Readme for Classic:
#   objects/         over the same-named files in vanilla_materials and
#                    vanilla_plants; they differ from 53.16's only in tile and
#                    colour tokens
#   graphics/        into vanilla_interface, where its graphics_interface.txt
#                    replaces graphics_classic.txt ID for ID
#   manual install/  over the install: colours, background, and DFHack's own
#                    art -- which is why this step comes after DFHack
#
# 53.16 writes non-fatal complaints to errorlog.txt about tokens HEWN takes from
# later versions (AMETHYSTENROD, CONDITION_SYN_CLASS). The fort still loads.
RUN curl -fL --retry 3 'https://dffd.bay12games.com/download.php?id=17744&f=HEWN1.05.zip' -o /tmp/hewn.zip \
    && echo 'b7d9aa7148a4e7a53f413c6d1498ad848c894744b10ae360e165cf57bd5e2812  /tmp/hewn.zip' | sha256sum -c - \
    && python3 -m zipfile -e /tmp/hewn.zip /tmp/hewn && rm /tmp/hewn.zip \
    && for f in /tmp/hewn/HEWN/objects/*.txt; do \
         dest=$(find data/vanilla -path '*/objects/*' -name "$(basename "$f")"); \
         [ -n "$dest" ] || { echo "HEWN: no vanilla file for $f" >&2; exit 1; }; \
         cp "$f" "$dest"; done \
    && rm data/vanilla/vanilla_interface/graphics/graphics_classic.txt \
    && cp -r /tmp/hewn/HEWN/graphics/. data/vanilla/vanilla_interface/graphics/ \
    && cp -r "/tmp/hewn/HEWN/manual install/data/." data/ \
    && cp -r "/tmp/hewn/HEWN/manual install/hack/." hack/ \
    && rm -rf /tmp/hewn \
    && sed -i 's/\[USE_CLASSIC_ASCII:YES\]/[USE_CLASSIC_ASCII:NO]/' prefs/init.txt \
    && grep -q '\[USE_CLASSIC_ASCII:NO\]' prefs/init.txt
# Three principals, because two of them are not the same principal.
#
#   dwarf   runs DF and the web server
#   agent   runs the model
#   harness a group both belong to, so they can share one state directory
#
# The reason for the split is on record: given nowhere to put a throwaway
# script, the agent wrote 23 of them into dfhack-config/scripts/ in 23 minutes
# and edited a harness script in place (JOURNAL 58). Every one became an
# invokable DFHack command the next turn inherited. Ownership alone does not
# stop that -- write on dfhack-config/ lets its owner unlink scripts/ whoever
# owns it -- so the agent has to be a different uid from the game.
#
# What this does NOT close, and the Dockerfile should not pretend otherwise:
# `dfhack-run lua` is arbitrary code execution INSIDE the DF process, which is
# `dwarf`. An agent that means to write the harness can still do it that way.
# Closing that would mean restricting the DFHack RPC surface, and DFHack is the
# agent's whole medium. See EXECUTIVE-CORE.md 2.4.
# WHICH fortress a turn writes into is NOT in this list. It was, briefly, as
# PLAY_FORT -- and it was a second copy of a fact the server writes to the pin
# file in the same breath, which is one copy too many (EXECUTIVE-CORE.md 11.6).
# The turn script reads the pin instead.
#
# What remains is `env_keep` rather than `--preserve-env` for the reason
# recorded in `play`: preserving on the command line needs the SETENV tag, which
# would let the caller put ANY variable into the agent's environment.
#
# THE SECOND RULE IS THE STOP BUTTON, and it needs no env_keep because `stop`
# reads nothing from the environment. It is here for the same reason the first
# one is: the server is `dwarf` and the turn's processes are `agent`, so the
# server cannot signal its own turn's process group -- killpg checks permission
# per member and returns EPERM. `stop` is the one line of privilege that lets a
# player stop an agent, and it takes a process group id and nothing else.
RUN groupadd --gid 1003 harness \
    && useradd --create-home --uid 1001 --groups harness dwarf \
    && useradd --create-home --uid 1002 --groups harness agent \
    && printf '%s\n' \
         'Defaults!/app/dfkit/play env_keep += "DF_ROOT DFKIT_ROOT DFK_HARNESS PLAY_MODELS PLAY_SESSION OPENROUTER_KEYFILE OPENROUTER_BASE_URL"' \
         'dwarf ALL=(agent) NOPASSWD: /app/dfkit/play' \
         'dwarf ALL=(agent) NOPASSWD: /app/dfkit/stop' > /etc/sudoers.d/agent \
    && chmod 440 /etc/sudoers.d/agent \
    && visudo -cf /etc/sudoers.d/agent
# Node and the agent runtime. Pinned exactly: pi is the thing that decides what
# happens to the fortress, and a silent minor bump is not a thing to discover
# from a fort that behaved differently.
RUN curl -fL --retry 3 https://nodejs.org/dist/v22.19.0/node-v22.19.0-linux-x64.tar.xz -o /tmp/node.tar.xz \
    && echo 'c0649af18e6a24f6fe5535a3e86b341dd49a8e71117c8b68bde973ef834f16f2  /tmp/node.tar.xz' | sha256sum -c - \
    && tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 && rm /tmp/node.tar.xz \
    && npm install -g @earendil-works/pi-coding-agent@0.85.1 \
    && npm cache clean --force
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
# matter who owns it. That is why the agent runs as its own uid (above) rather
# than as the game -- and why the boundary stops at the shell and not at Lua.
#
# harness/ is the one place BOTH principals write: the game's Lua puts the
# anchor and the site binding there, and the agent puts its session transcripts,
# its scratch scripts and its harness reports there. So it is group-owned by
# `harness` and setgid, and both processes run with umask 002 (server.py sets it
# for itself and DF; play sets it for the agent). Without the umask, setgid
# gives the right GROUP and still mode 644, and the second principal to touch a
# file cannot write it -- which surfaces as a restored fortress whose anchor the
# agent can read and not update.
#
# `forts/` and not `forts/<key>/state`: which fortresses a container holds is
# not knowable at build time (EXECUTIVE-CORE.md 11.1), so each fortress's
# directory is made by whichever principal reaches it first and inherits the
# group and the setgid bit from this one. Pre-creating a flat `state/` here is
# what left an empty directory in the shared root looking exactly like the old
# layout coming back.
RUN chown -R root:root /opt/df \
    && chown -R dwarf:dwarf /opt/df/userdata /opt/df/prefs /opt/df/dfhack-config \
    && install -o dwarf -g harness -m 2775 -d /opt/df/harness /opt/df/harness/forts \
    && install -o dwarf -g harness -m 2750 -d /opt/df/secrets \
    && for f in stdout.log stderr.log gamelog.txt errorlog.txt; do \
         install -o dwarf -g dwarf /dev/null "/opt/df/$f"; done \
    && ln -s /app/dfkit/dfk /usr/local/bin/dfk \
    && ln -s /app/dfkit/lib/dfhack-run /usr/local/bin/dfhack-run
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
