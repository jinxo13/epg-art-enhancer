#!/bin/sh
# Sets up EPG-Art-Enhancer: checks Docker, asks for what .env is missing, and starts it.
# Run it again at any time, also after updating the code: it keeps what is set already.
set -e
umask 077  # what it writes holds a key
cd "$(dirname "$0")"

say() { printf '%s\n' "$*"; }
stop() { printf '\n%s\n' "$*" >&2; exit 1; }

# ask QUESTION: the answer is left in $answer
ask() {
    printf '%s ' "$1"
    IFS= read -r answer || stop "No answer was given, so nothing was started."
}

# setting NAME: its value in .env, or nothing
setting() { sed -n "s/^$1=//p" .env | tail -n 1; }

# keep NAME VALUE: writes it to .env, in place of the line there, even one that is commented out
keep() {
    NAME=$1 VALUE=$2 awk '
        BEGIN { name = ENVIRON["NAME"]; line = name "=" ENVIRON["VALUE"] }
        index($0, name "=") == 1 || index($0, "#" name "=") == 1 { if (!done) print line; done = 1; next }
        { print }
        END { if (!done) print line }' .env > .env.new
    cat .env.new > .env
    rm -f .env.new
}

is_home_address() {
    printf '%s\n' "$1" | grep -Eq '^(10\.[0-9]{1,3}|192\.168|172\.(1[6-9]|2[0-9]|3[01]))\.[0-9]{1,3}\.[0-9]{1,3}$'
}

# This computer's address on the home network, as far as can be told
own_address() {
    if grep -qi microsoft /proc/version 2>/dev/null; then
        return 0  # Windows (WSL): the address seen here is not the one on the home network
    elif command -v ip >/dev/null 2>&1; then
        ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1
    elif command -v ipconfig >/dev/null 2>&1; then  # a Mac
        ipconfig getifaddr "$(route -n get default 2>/dev/null | awk '/interface:/ { print $2 }')" 2>/dev/null || true
    fi
}

# free_port PORT ADDRESS: that port, or the next one that nothing answers on
free_port() {
    port=$1
    while :; do
        code=0
        curl -s -o /dev/null --noproxy '*' --max-time 2 "http://$2:$port/" || code=$?
        case $code in 7 | 28) break ;; esac  # nothing there, or no answer at all: an address that is not in use
        port=$((port + 1))
    done
    say "$port"
}

# ---- Docker ----
command -v docker >/dev/null 2>&1 || stop "Docker is needed. Install it from https://docs.docker.com/get-docker/ and run this again."
docker compose version >/dev/null 2>&1 || stop "Docker Compose is needed. See https://docs.docker.com/compose/install/"
docker info >/dev/null 2>&1 || stop "Docker does not answer. Start it, or check that you may use it (on Linux: sudo usermod -aG docker \$USER, then log in again)."
command -v curl >/dev/null 2>&1 || stop "curl is needed. Install it and run this again."
say "Docker is ready."

if other=$(docker container inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' epg-art-enhancer 2>/dev/null) &&
    [ "$other" != "$(pwd -P)" ] && [ "$other" != "$(pwd)" ]; then
    stop "EPG-Art-Enhancer is already installed${other:+ from $other}. Use that one, or remove it first: docker rm -f epg-art-enhancer"
fi
if [ -n "$(docker ps -q --filter label=com.docker.compose.project=fetchtvweb --filter label=com.docker.compose.service=epg-art-enhancer)" ]; then
    say
    say "FetchTVWeb already runs an EPG-Art-Enhancer of its own here, so you do not need this one."
    ask "Set up another anyway? [y/N]"
    case $answer in [Yy]*) ;; *) stop "Nothing was changed." ;; esac
fi

[ -f .env ] || cp .env.example .env
chmod 600 .env  # it holds a key

# ---- the questions ----
if [ -z "$(setting TMDB_API_KEY)" ]; then
    say
    say "For pictures, ratings and cast, paste a free TMDB key from https://www.themoviedb.org/settings/api"
    while :; do
        ask "TMDB key (Enter to leave it for later):"
        key=$(printf '%s' "$answer" | tr -d '[:space:]')
        [ -n "$key" ] || break
        if printf '%s' "$key" | LC_ALL=C grep -q '[^A-Za-z0-9._-]'; then
            say "That does not look like a key."
            continue
        fi
        # on stdin, so that the key is not in the list of processes
        case $key in
            *.*) asked="header = \"Authorization: Bearer $key\"" url='https://api.themoviedb.org/3/configuration' ;;
            *) asked='' url="https://api.themoviedb.org/3/configuration?api_key=$key" ;;
        esac
        status=$(printf 'url = "%s"\n%s\n' "$url" "$asked" | curl -s -o /dev/null --max-time 15 -w '%{http_code}' -K - || true)
        if [ "$status" = 401 ]; then
            say "TMDB does not accept that key. Copy the API Key, or the API Read Access Token."
            continue
        fi
        if [ "$status" = 200 ]; then say "TMDB accepts it."; else say "TMDB could not be asked now, so the key is not checked."; fi
        keep TMDB_API_KEY "$key"
        break
    done
fi

new_address=''
if [ -z "$(setting BIND_ADDRESS)" ]; then
    found=$(own_address)
    is_home_address "$found" || found=''
    say
    say "Your player reaches the guide and its pictures at this computer's address on your home network."
    while :; do
        if [ -n "$found" ]; then ask "Address (Enter for $found):"; else ask "Address, such as 192.168.1.10:"; fi
        new_address=${answer:-$found}
        if is_home_address "$new_address"; then break; fi
        say "It looks like 192.168.1.10."
    done
    keep BIND_ADDRESS "$new_address"
fi
address=$(setting BIND_ADDRESS)

if [ -z "$(setting TZ)" ]; then
    zone=$(readlink /etc/localtime 2>/dev/null | sed -n 's|.*/zoneinfo/||p')
    [ -z "$zone" ] || keep TZ "$zone"
fi

# The container runs as the owner of the data folder
if [ -z "$(setting DATA_PATH)" ] && [ ! -d data ]; then
    mkdir data
    if [ "$(id -u)" = 0 ]; then
        chown "$(setting PUID | grep . || echo 1000):$(setting PGID | grep . || echo 1000)" data
    elif [ -z "$(setting PUID)" ]; then
        keep PUID "$(id -u)"
        keep PGID "$(id -g)"
    fi
fi

# ---- start it ----
if [ -z "$(docker compose ps -q 2>/dev/null)" ]; then  # it does not have its port yet, so that has to be free
    wanted=$(setting HOST_PORT)
    wanted=${wanted:-5006}
    port=$(free_port "$wanted" "$address")
    if [ "$port" != "$wanted" ]; then
        say "Port $wanted is in use, so $port is used instead."
        keep HOST_PORT "$port"
    fi
fi
say
say "Building and starting. The first time takes a few minutes…"
if ! { docker compose build && docker compose up -d; } > setup.log 2>&1; then
    tail -n 20 setup.log >&2
    if [ -n "$new_address" ]; then
        keep BIND_ADDRESS ''  # so that it is asked for again
        say "If that is about $new_address, it may not be this computer's address. Run this again to give another."
    fi
    stop "It did not start. All of what was said is in setup.log"
fi

# asked from inside, as an override file can leave it without a port on this computer
tries=0
until docker compose exec -T epg-art-enhancer python -c \
    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/guide', timeout=3)" 2>/dev/null; do
    tries=$((tries + 1))
    [ "$tries" -lt 30 ] || stop "It started, but its page does not open. See: docker compose logs epg-art-enhancer"
    sleep 2
done
rm -f setup.log

port=$(setting HOST_PORT)
site=$(setting PUBLIC_URL)
site=${site:-http://$address:${port:-5006}}
say
say "EPG-Art-Enhancer is ready. Choose your TV guide: ${site%/}/guide"
say "Then give your player this address:              ${site%/}/guide.xml"
