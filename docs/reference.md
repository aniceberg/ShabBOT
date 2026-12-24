# ShabBOT reference

The details behind the [setup guide](../README.md): how routines and times work, override gestures, test mode, and every entity and action.

## Concepts

**Block**: one continuous Shabbat/Yom Tov, from candle lighting to havdalah (1–3 days).
**Slot**: each day in a block has a *night* meal (the evening before) and a *day* meal. Slot keys look like `2026-10-10/night`.

**Routine**: runs for a night, a day, or the whole block ("baseline"). Each row keeps one or more devices on (or off) between two times (add several devices to a row to give them the same schedule). Drag the ⋮⋮ handle to reorder rows, routines within each list, or default rules (where order breaks ties). **Duplicate routine** makes an editable copy (e.g. start "Lunch hosting guests" from "Standard lunch"), and **Copy rows from…** adds another routine's rows to the one you're editing. When meal routines and the baseline overlap, the meal wins.

**Baseline rows** apply to every Shabbat/Yom Tov whatever the meal plans, and each can **repeat**:
- *Once* (default): times count from the first evening, so `7:00am` means the next morning and `3:00pm` means that Friday afternoon.
- *Every night*: read in each evening's frame (evening → next morning), e.g. bedroom lights off `sunset` → `sunrise` every night of a 2- or 3-day Yom Tov.
- *Every day*: read on each day itself, e.g. closet lights on `7:00am` → `10:00am` every morning of a 2- or 3-day Yom Tov.

**Time expressions**

| Example | Meaning |
|---|---|
| `sunset+18m`, `candle_lighting-30m`, `tzeit+1h30m` | zman with an offset |
| `11:45pm`, `23:45`, `1:00am` | clock time (on a night slot, morning times mean the next morning) |
| `midnight` | 12:00 AM after the evening |
| `max(sunset+18m, 7pm)` | later of the two |
| `10pm` → `6am`, `sunset` → `sunrise` | an end before the start is read as the next day ("crosses midnight") |
| `slot_start`, `slot_end` | start/end of this meal period |

Available zmanim: `alot`, `sunrise`, `chatzot`, `mincha_gedola`, `plag`, `candle_lighting` (when candles are lit that night), `sunset`, `tzeit` (8.5°), `havdalah` (the end of this Shabbat/Yom Tov, as configured).

**Early Shabbat (summer)**: Settings → Early Shabbat lights candles at a fixed time (e.g. 7:00 PM) on Fridays when the normal time would be later than a cutoff (e.g. 7:15 PM), never before plag hamincha, and only on a plain Shabbat (not when it is also Yom Tov). Device protection starts at the early time, and routine rows written with `candle_lighting` move with it; rows written with `sunset` don't, so prefer `candle_lighting` for anything tied to the start of Shabbat.

**Which routine runs** (most specific first):
1. Nothing, during a vacation pause. A pause stops routines, protection, reminders and the Omer.
2. A choice made for that date on the calendar (a different routine, or *Skip this meal*).
3. The default rule with the most matching conditions (kind of day, holiday, day number, weekday); ties go to the rule higher in the list.

## Overrides

Configure each device on the **Devices** tab.

| Gesture | Use for | How |
|---|---|---|
| **Button event** | Zooz / Z-Wave scene switches, Lutron Pico & RA3 keypads, ZHA/Hue remotes | "Use Z-Wave triple-tap" fills in Central Scene 3× (scene 001 = up paddle starts, 002 = down paddle ends). Or press **Learn** and do the gesture. |
| **Flip the switch quickly** | Caséta, Kasa, Wemo (on/off only) | e.g. 3 flips within 6 seconds starts (and ends) an override |
| **Keep turning it back** | on/off-only switches | if someone undoes ShabBOT's correction 3 times in 2 minutes, the last one sticks |
| **Override now** | anyone | panel button, or `shabbot.start_override` from a dashboard |

Z-Wave note: Zooz switches send scene events only when *scene control* is enabled in the device parameters.

"Also override these devices" lets a single switch's gesture release a whole room.

## After a power cut or restart

ShabBOT saves the time every minute, so when Home Assistant starts it knows how long it was down. On Linux (Home Assistant OS, Docker, a NAS) it also knows whether the whole machine rebooted, which is what a power cut looks like.

| What happened | What ShabBOT does once Home Assistant has started |
|---|---|
| Home Assistant was down or restarted | Sets each device to what the schedule wants now. A device with nothing scheduled now gets the last change it missed, e.g. an "off" at 10:30 AM. |
| The machine rebooted | The same, and sends the last scheduled "off" of this Shabbat/Yom Tov again, even if it was sent before the outage, because outlets can come back on by themselves. Switches and lights are sent their state even if Home Assistant already shows it, since that may be out of date. |

- A device that's still offline is retried every minute for 30 minutes, whether or not it's protected.
- Once Shabbat/Yom Tov is over, a change missed more than 12 hours ago is dropped, except an "off" after a reboot.
- If the machine starts with the wrong time (a Raspberry Pi without a clock battery) and the clock is corrected later, ShabBOT recovers then.
- Overrides that were running are forgotten. Missed reminders and Omer announcements aren't said late.
- Dry run and vacation pauses still apply.
- The **Activity** tab shows how long ShabBOT was down and how many devices it set. If you chose a notification service, outages that touched Shabbat/Yom Tov or any device are sent there too.

ShabBOT can't see a power cut that Home Assistant itself didn't lose power in (it's on a battery backup). Protected devices with something scheduled are still corrected within about a minute of reporting the wrong state.

For this to work, set the machine to **power on by itself** when power returns, and choose "off" as the power-loss state of any outlet that heats something, since that's how it stays until Home Assistant is up.

## Test mode

The **Test** tab rehearses the schedule on your real devices. Pick a range (it defaults to the next Shabbat/Yom Tov, an hour either side) and ShabBOT steps through every scheduled change in it, grouped by time:

1. It lists what's about to change, e.g. `Simulating 10/23/26 @ 5:44 PM (Candle lighting − 20 min) events: Master Bedroom: OFF`. Times that come from zmanim show where they came from. You can first flip those devices to the opposite state, so you can see the change happen.
2. **Begin test** sends the changes (even in dry run). Then mark the event **Pass** or **Fail**; on Fail, mark each device.
3. **Skip** moves on without testing (its devices are marked skipped). **Back** returns to an earlier event: its results are kept unless you press **Re-test**.
4. At the end, or if you **Cancel test** midway, a summary lists every event done so far with each device's Pass/Fail/Skipped; **Copy results** copies it as text.

While a test runs, protection and the real schedule are paused. When it ends (or after 30 idle minutes), every device it touched goes back to what the schedule wants now, or else to how it was before. Tests can't start during Shabbat/Yom Tov.

## Entities & actions

| Entity | |
|---|---|
| `binary_sensor.shabbot_issur_melacha` | on from candle lighting to havdalah |
| `calendar.shabbot_shabbat_yom_tov`, `calendar.shabbot_routines` | also visible in HA's Calendar |
| `sensor.shabbot_next_candle_lighting`, `sensor.shabbot_next_havdalah` | timestamps |
| `sensor.shabbot_active_overrides` | count, with details in attributes |
| `select.shabbot_mode` | Normal / your vacation pauses (selecting one starts it today, open-ended; Normal ends it) |
| `switch.shabbot_device_protection`, `switch.shabbot_dry_run` | |

Actions: `shabbot.start_override`, `shabbot.end_override`, `shabbot.set_slot_routine`, `shabbot.skip_slot`, `shabbot.reconcile`.
