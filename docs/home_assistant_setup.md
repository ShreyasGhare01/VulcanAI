# Home Assistant for Vulcan (free, on the Ubuntu ThinkPad)

Vulcan controls lights, plugs and LED strips through [Home Assistant](https://www.home-assistant.io),
a free program that runs on your own computer and talks to the devices over your Wi-Fi. Vulcan
never talks to a device or a brand's cloud itself: it asks Home Assistant, over Home Assistant's
own REST API. This guide sets it up on the ThinkPad with Docker. It takes about 20 minutes.

What you get once it's set up:

| Say or type | What happens |
| --- | --- |
| `lights off`, `turn on the lights` | Every light. |
| `turn on the desk plug`, `switch the fan off`, `toggle the lamp` | One device, by its name in Home Assistant. |
| `bedroom lights off`, `turn on the lights in the kitchen` | The lights in that area (room). |
| `set the LEDs to red`, `make the desk lamp warm white at 40%` | Colour, and brightness if you say it. |
| `set the bedroom lights to 30%`, `dim the lights`, `brighten the desk lamp` | Brightness. |
| `lock the front door`, `unlock the back door`, `close the garage door`, `open the blinds` | Locks, garage doors, blinds and gates, **after you approve** in the HUD. |

Lights, plugs, LED strips and fans run with no pop-up (the `smarthome` skill), like volume and
brightness. Locks, doors and gates always ask first (the `homesecurity` skill), and are refused
when no HUD is open to ask in. Alarm panels are left out: do those in Home Assistant itself.

## 1. Install Docker

```bash
sudo apt update
sudo apt install -y docker.io docker-compose-v2
sudo usermod -aG docker $USER   # then log out and back in, so `docker` works without sudo
```

## 2. Run Home Assistant

Make a folder for its settings and a `compose.yaml` in it:

```bash
mkdir -p ~/homeassistant/config
cd ~/homeassistant
nano compose.yaml
```

Paste this (it's Home Assistant's own example; change the time zone to yours):

```yaml
services:
  homeassistant:
    container_name: homeassistant
    image: "ghcr.io/home-assistant/home-assistant:stable"
    volumes:
      - ./config:/config
      - /etc/localtime:/etc/localtime:ro
      - /run/dbus:/run/dbus:ro
    restart: unless-stopped
    stop_grace_period: 60s
    privileged: true
    network_mode: host
    environment:
      TZ: Etc/UTC   # your time zone: run `timedatectl` to see it
```

Start it:

```bash
docker compose up -d
```

`network_mode: host` matters: Home Assistant finds most devices by listening on your home
network. `restart: unless-stopped` starts it again after a reboot.

Keep it up to date (Home Assistant asked everyone to update to 2026.12.2 or later for a security
fix in December 2026):

```bash
cd ~/homeassistant && docker compose pull && docker compose up -d
```

**The laptop must stay on and awake** for the lights to answer. If you close the lid, set
Settings > Power so it doesn't suspend on AC power, or later move Home Assistant to a small
always-on box (a Raspberry Pi or an old PC).

## 3. First start

Open <http://localhost:8123> in a browser, make your Home Assistant account, and name your home.
It lists the devices it already found on your network under **Settings > Devices & services >
Discovered**: click **Add** on each one you want.

**Give devices clear names** ("Desk Plug", "LED Strip", "Bedside Lamp") and **put them in areas**
("Bedroom", "Living Room"). Vulcan finds them by exactly those names and areas.

## 4. Add your brands

Most brands have an integration under **Settings > Devices & services > Add integration**.
Search for the brand's name. Some work entirely on your network (fast, and they keep working if
the internet is down); others go through the brand's cloud (slower, and needs your account).

| Brand | Integration to add | Local or cloud |
| --- | --- | --- |
| TP-Link Kasa / Tapo plugs and bulbs | TP-Link Smart Home | Local |
| Philips Hue | Philips Hue (needs the Hue Bridge) | Local |
| WiZ bulbs | WiZ | Local |
| LIFX | LIFX | Local |
| Govee LED strips | Govee lights local (switch on "LAN Control" for each device in the Govee app first) | Local |
| Shelly | Shelly | Local |
| Smart Life / Tuya and most unbranded plugs | Tuya (sign in with the Smart Life app's QR code) | Cloud |
| Meross | Meross isn't built in; there's a community add-on through HACS | Cloud or local |
| Amazon Smart Plug, Echo Glow | Alexa Devices (signs in to your Amazon account; needs an authenticator app for 2-step sign-in, not SMS) | Cloud |
| Matter devices | Matter (needs the separate Matter Server; skip this at first) | Local |

**Devices that only work through Alexa.** If a plug or light was only ever set up in the Alexa
app and its brand isn't in Home Assistant's list, it can't be reached directly. Check the box or
the brand's own app for the brand name and add that integration; Alexa Devices covers Amazon's
own plugs and lights. Your Alexa routines and voice control keep working either way: Home
Assistant doesn't take the devices away from Alexa.

## 5. Connect Vulcan

1. In Home Assistant, click your name (bottom left) > **Security** tab > **Long-lived access
   tokens** > **Create token**. Name it "Vulcan" and copy it (it's shown once).
2. In Vulcan's HUD: **Settings > System**. Set **Home Assistant address** to
   `http://localhost:8123` (or `http://homeassistant.local:8123` if it runs on another machine)
   and **Save**. Paste the token in the **Home Assistant** box below it and **Save**.
3. Click **Test connection**. It shows Home Assistant's version and the devices and areas Vulcan
   can reach. Nothing is switched.
4. In **Capabilities**, switch on **smarthome** (lights, plugs, LEDs) and, only if you have smart
   locks or garage doors, **homesecurity**.
5. Say or type `lights off`.

The token is kept in `<workspace>/home_assistant_token`, readable only by your user account, or
in the `VULCAN_HOME_TOKEN` environment variable (which wins). The HUD never shows it again, and
Vulcan's logs, Life Log and replies never include it. To stop Vulcan using it, click **Remove** in
the same box, or delete the token in Home Assistant.

## When something doesn't work

- **"Home Assistant isn't set up yet"**: the address or the token is missing in Settings.
- **"Couldn't reach Home Assistant"**: it isn't running (`docker ps`), or the address is wrong.
- **"refused the access token"**: the token was deleted or mistyped. Make a new one.
- **"I couldn't find 'kitchen'"**: no device or area by that name. Test connection lists them.
- **"More than one ... fits"**: say the full name ("desk lamp", not "desk").
- **A sentence went to the chat instead**: only the phrases above are instant. "Turn off
  notifications", "turn the sound off" and anything about the screen or the computer go to
  the controls skill or the model, never to Home Assistant.
