# Kevo Plus for Home Assistant

<!-- ha-marketplace:exclude-start -->
[![Open in the Marketplace](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=AnthonyBe&repository=home-assistant-kevo&category=integration)
[![Add the integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=kevo_plus)

[![Validate](https://github.com/AnthonyBe/home-assistant-kevo/actions/workflows/validate.yml/badge.svg)](https://github.com/AnthonyBe/home-assistant-kevo/actions/workflows/validate.yml)
<!-- ha-marketplace:exclude-end -->

<a href="https://www.buymeacoffee.com/AnthonyBe" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/default-orange.png" alt="Buy Me A Coffee" height="28" width="119"></a>

Lock, unlock and monitor Kwikset **Kevo** smart locks from Home
Assistant, through the Kevo Plus cloud. Lock changes are pushed to Home
Assistant, so there is no polling.

Maintained fork of [dcmeglio/home-assistant-kevo](https://github.com/dcmeglio/home-assistant-kevo),
rewritten in 2.0 for current Home Assistant releases. It has **no third-party
Python dependencies**: the Kevo cloud client is part of the integration and
uses Home Assistant's own HTTP session.

## Supported devices

- Kwikset Kevo Bluetooth deadbolts (1st and 2nd generation) paired with a
  **Kevo Plus** gateway (hub). Other locks that appear in your mykevo.com
  account should work the same way, but only Kwikset Kevo has been tested.
- Locks are reached only through the Kevo cloud (mykevo.com). Locks without a
  Kevo Plus gateway, and other Kwikset lines such as Halo or Aura, are not
  supported.

## What you need

- Home Assistant **2026.11** or newer
- A Kevo lock paired with a Kevo Plus gateway that is online
- A mykevo.com account using the current Kevo sign-in, holding **Admin
  eKeys** for the locks you want to control

<!-- ha-marketplace:exclude-start -->
## Install

Kevo Plus is a community integration, installed from the Home Assistant
Marketplace (**Settings → Marketplace**, built in since 2026.11; it replaces
HACS).

1. Use the **Open in the Marketplace** button above, or in the Marketplace
   choose **Add from link** and enter
   `https://github.com/AnthonyBe/home-assistant-kevo`.
2. Install **Kevo Plus**.
<!-- ha-marketplace:exclude-end -->

## Betas

Some versions are published as a beta first, such as 2.2.0b1, to try them on
real locks. You only get them if you ask for them:

1. Back up Home Assistant.
2. Open **Kevo Plus** in the Marketplace and select **Include pre-releases** in
   the ⋮ menu. The beta then shows up under **Settings → Updates**, but only
   while it is newer than the latest normal release. Later ones can take up to
   48 hours to appear; restarting Home Assistant checks sooner.
3. Install it and restart Home Assistant.

The normal release that follows replaces the beta. To leave earlier, clear
**Include pre-releases** and restore the backup, which also undoes your other
changes since then. Please report problems as an
[issue](https://github.com/AnthonyBe/home-assistant-kevo/issues), with the
version and the diagnostics.

## Set up

1. Go to **Settings → Devices & services → Add integration → Kevo Plus**.
2. Sign in with your mykevo.com email address and password.
3. Choose the locks to add. Each becomes a device.

### Settings you can change later

| Where | What |
| --- | --- |
| Kevo Plus → **Configure** | Which locks are included. Devices for locks you deselect are removed. |
| Kevo Plus → ⋮ → **Reconfigure** | The email address or password for the same Kevo account. |
| Re-authentication prompt | Shown automatically if Kevo stops accepting the saved password. |

## Entities

Each lock is a device with:

| Entity | Description |
| --- | --- |
| Lock | Lock and unlock. Shows locked, unlocked, locking, unlocking and jammed. |
| Battery | Battery level in % (diagnostic). |

## How lock changes reach Home Assistant

Home Assistant keeps one connection open to the Kevo cloud, which pushes a
message when the gateway reports a change, whether the lock was turned by hand,
by key, from the Kevo app or from Home Assistant.

### How long a change takes

**Allow about 20 seconds** for a change to show up, or a minute to be safe.
That's an estimate from a few tests on one system, not a limit. Home Assistant
never talks to the lock itself, so every change makes this trip:

```text
Turned by hand or key:

        Bluetooth            internet               internet
  Lock -----------> Gateway ----------> Kevo cloud ----------> Home Assistant

Lock or unlock from Home Assistant:

  1. The command goes out, and the bolt turns

                  internet               internet            Bluetooth
  Home Assistant ----------> Kevo cloud ----------> Gateway -----------> Lock

  2. The result comes back

        Bluetooth            internet               internet
  Lock -----------> Gateway ----------> Kevo cloud ----------> Home Assistant
```

| Step | Where time goes |
| --- | --- |
| Lock and gateway | Probably most of it. The lock runs on batteries and uses low-power Bluetooth. Distance, walls and low batteries can add to it. |
| Bolt turning | A moment, for commands only. |
| Gateway and Kevo cloud | Your internet connection, and however busy Kevo is. |
| Kevo cloud to Home Assistant | However long Kevo takes to send it. The integration doesn't wait for a next poll: it shows each message as it arrives. |

Kevo doesn't publish timings, and the integration only sees the end of the trip.
What we do know:

- **From Home Assistant:** 8 and 14 seconds from the command to the result, in
  tests with 2.2.0b1. The lock shows as **locking** or **unlocking** once Kevo
  confirms that it has the command.
- **By hand:** six turns, about a minute apart, also with 2.2.0b1. Only the
  minute of each turn was noted. Counted from the start of that minute, five
  showed up within about 20 seconds and one within about 54, so the real delays
  are probably shorter. Nothing shows until the message arrives, so the old
  position stays visible until then.
- **By key:** not measured, but it makes the same trip.
- **Very quick turns may never show up.** If you lock and unlock again soon
  after, Kevo may only report where the bolt ended up. On one system, a change
  of 6 seconds wasn't reported at all, while one of 18 seconds was. The limit
  can differ each time.

For automations, this means:

- Don't rely on seeing a lock change that lasts less than about 30 seconds.
- To react as soon as a door opens, use a door sensor. A lock only knows where
  its bolt is, not whether the door is closed.

### After an outage

Each time the connection is made (at start-up and after any outage), the
current state of every lock is read before the entities become available, so
changes made while disconnected are picked up. While the connection is down,
the entities show as **unavailable** and it is retried with increasing delays
(up to 1 minute).

If Kevo ends the session, the integration signs in again with the saved
password. You are only asked for a password if Kevo rejects that one.

A minute after each command and each new connection, the integration asks Kevo
for the lock's position once more, in case a message got lost. If Kevo doesn't
answer after a command, the lock shows as **unknown**. It asks again every
minute until it gets an answer.

## Examples

Lock the front door at 10 pm if it is unlocked:

```yaml
triggers:
  - trigger: time
    at: "22:00:00"
conditions:
  - condition: state
    entity_id: lock.front_door_lock
    state: unlocked
actions:
  - action: lock.lock
    target:
      entity_id: lock.front_door_lock
```

Get a notification when a lock jams:

```yaml
triggers:
  - trigger: state
    entity_id:
      - lock.front_door_lock
      - lock.back_door_lock
    to: jammed
actions:
  - action: notify.notify
    data:
      message: "{{ trigger.to_state.name }} is jammed"
```

Other ideas: lock every door when everyone has left, unlock for a trusted
arrival, or alert when a battery drops below 20%.

## Known limitations

- **Cloud only.** Control needs the Kevo cloud, the Kevo Plus gateway and your
  internet connection. There is no local control, and nothing works while any
  of those is down.
- **Admin eKeys.** Locks shared with you as a standard (non-admin) eKey can't
  be controlled and fail with an error.
- **Changes take a while.** Allow about 20 seconds, or a minute to be safe. Very
  quick turns may be missed; see [How long a change takes](#how-long-a-change-takes).
- **No access history.** Who locked or unlocked a door, and eKey management,
  are not available; use the Kevo app for those.
- **Battery level** is whatever the lock reports to the Kevo cloud, which
  may change only in large steps.
- **Unofficial API.** Kevo has no public API; this integration uses the same
  cloud service as the mykevo.com web app, which Kwikset could change.

## Troubleshooting

- **Entities are unavailable:** check that the Kevo Plus gateway is online and
  that the locks respond in the Kevo app. The integration reconnects by
  itself. The diagnostics (below) list the latest 20 outages since it was
  loaded: when each began, how long it lasted and why.
- **Sign-in fails:** make sure you can sign in at mykevo.com with the same
  details. Use **Reconfigure** to change them.
- **Diagnostics:** Kevo Plus → ⋮ → **Download diagnostics** gives the
  connection and lock state with your email, password and lock IDs removed.
  Attach it to any issue you open.
- **Debug logging:** Kevo Plus → ⋮ → **Enable debug logging**, reproduce the
  problem, then disable it to download the log.

Report problems at
[github.com/AnthonyBe/home-assistant-kevo/issues](https://github.com/AnthonyBe/home-assistant-kevo/issues),
but report security problems privately: see [SECURITY.md](SECURITY.md).

## Remove the integration

1. Go to **Settings → Devices & services → Kevo Plus**, open the ⋮ menu and
   choose **Delete**. This removes the locks' devices and entities from Home
   Assistant; nothing changes on the locks or in your Kevo account.
2. To remove the files too, uninstall **Kevo Plus** in the Marketplace and
   restart Home Assistant.

## Coming from dcmeglio/home-assistant-kevo

Both repositories install the `kevo_plus` domain, and the Marketplace allows
only one repository per domain and won't uninstall an integration that is
still configured. To switch:

1. Back up Home Assistant and have your mykevo.com details ready.
2. In the Marketplace, open the old repository, choose **Delete and
   uninstall**, and restart.
3. Install this repository from the Marketplace and restart again.
4. Set up Kevo Plus and select the same locks.

Home Assistant keeps removed devices and entities for 30 days and restores
them when the same locks are added again, so device IDs, entity IDs, areas,
names and history carry over. Other integrations attached to the lock devices,
such as Battery Notes, reconnect by themselves. Two names change from 1.x:
the lock entity is named after the device ("Front Door" rather than "Front
Door Lock"), and the battery sensor is named "Battery" and is diagnostic.

## Quality

This integration is maintained to a **Platinum-equivalent** standard on the
Home Assistant [integration quality scale](https://contributors.home-assistant.io/core/quality-scale/).
Custom integrations aren't given an official tier, so this is a self-assessment:
every rule that applies to a cloud-push lock integration is followed, from
Bronze through Platinum, including:

- **Platinum:** fully async Kevo client, Home Assistant's own web session
  injected into it, and strict typing (`mypy --strict`).
- **Gold:** devices, diagnostics, reconfiguration, stale and newly listed
  devices handled automatically, translated errors, entity categories and
  device classes, and user documentation.
- **Silver:** re-authentication, entities unavailable while the cloud
  connection is down (logged once), clean unloading, and over 95% test
  coverage.
- **Bronze:** UI setup with tested config flow, unique IDs, entity naming and
  runtime data.

Rules that don't apply are skipped, for example discovery (Kevo is cloud only)
and service actions (the integration adds none). Every change goes through a
pull request with automated tests on the oldest supported and the newest
Home Assistant release (betas included), hassfest and Marketplace validation.

## Credits

Based on [dcmeglio/home-assistant-kevo](https://github.com/dcmeglio/home-assistant-kevo).
The Kevo cloud client is derived from aiokevoplus / pykevoplus by cseelye and
Dominick Meglio (MIT); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

<!-- ha-marketplace:exclude-start -->
## Development

See [CONTRIBUTING.md](https://github.com/AnthonyBe/home-assistant-kevo/blob/master/CONTRIBUTING.md)
for the set-up, the checks and the standard every change must meet.
<!-- ha-marketplace:exclude-end -->
