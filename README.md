<p align="center"><img src="assets/banner.svg" alt="ShabBOT: Shabbat &amp; Yom Tov automation for Home Assistant" width="640"></p>

<p align="center">
  <a href="https://github.com/aniceberg/ShabBOT/releases/latest"><img src="https://img.shields.io/github/v/release/aniceberg/ShabBOT?label=release" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2026.9%2B-41BDF5" alt="Home Assistant 2026.9 or newer">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/aniceberg/ShabBOT" alt="License: GPL-3.0"></a>
</p>

# ShabBOT for Home Assistant

Set your home's Shabbat and Yom Tov schedule once, and ShabBOT runs it. It works out the times, turns your devices on and off, and puts back anything that changes by accident. Your devices stay in Home Assistant, whether they're Lutron, SmartThings, Z-Wave, Kasa or anything else.

- **Calendar:** see every Shabbat and Yom Tov by year, month, week or day, with the routine planned for each meal.
- **Routines:** build plans like "Standard Friday night" or "Lunch hosting guests" from rows such as *chandelier on from `sunset+18m` until `11:45pm`*.
- **Default rules:** choose a routine for each meal once, then change or skip any single meal from the calendar.
- **Vacation mode:** pause everything (routines, protection, reminders and the Omer) now, until a date, from a date, or for a date range.
- **Device protection:** if a device changes unexpectedly during Shabbat or Yom Tov, ShabBOT puts it back. It also asks protected devices for their real state every 10 minutes (change it under **Settings › Behavior**), and right after a Z-Wave paddle press, to catch switches that don't report presses at the wall.
- **Power cut recovery:** when Home Assistant comes back, ShabBOT puts devices where they should be, including any "off" they missed. See [after a power cut](docs/reference.md#after-a-power-cut-or-restart).
- **Intentional overrides:** a triple-tap or a learned button press pauses protection on a device for a set time.
- **Test mode:** rehearse the schedule on your real devices before you rely on it.
- **Spoken reminders:** your speakers count down to candle lighting and shkia, say when to stop melacha, and say when it's permitted again.
- **Sefirat Haomer:** your speakers announce each night's count, in your nusach, at the time you choose.
- **Built-in zmanim:** ShabBOT calculates its own times and doesn't need Home Assistant's Jewish Calendar integration.

## What you need

- Home Assistant 2026.9 or newer, on any install type (OS, Supervised, Container or Core)
- Your home's location and time zone set correctly in Home Assistant, because all zmanim are calculated from them
- Devices already in Home Assistant: lights, switches, input booleans, fans, climate, covers, media players or water heaters
- An administrator login to make changes (other users can open the panel)
- For spoken reminders and the Omer: speakers in Home Assistant and a text-to-speech engine. The Omer's Hebrew read-out needs an engine that speaks Hebrew; see [Hebrew voices](#hebrew-voices)

## Set it up

### 1. Install

ShabBOT is listed in the Marketplace (formerly HACS), so you don't need to add a repository first. Open **Settings → Marketplace**, search for **ShabBOT** and choose **Install**. Restart Home Assistant if it asks you to.

The Marketplace needs Home Assistant 2026.11 or newer. On older versions, open HACS, search for **ShabBOT** and download it.

### 2. Add the integration

[![Add ShabBOT to Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=shabbot)

Or go to **Settings → Devices & services → Add integration → ShabBOT**. Then set your minhagim:

| Setting | Starts at | Notes |
| --- | --- | --- |
| Candle lighting | 18 minutes before sunset | Use your community's time |
| Havdalah | Sun 8.5° below the horizon | Or choose a fixed number of minutes after sunset |
| Israel | Off | Turn on for one-day Yom Tov |

You can change these later on ShabBOT's **Settings** tab. **ShabBOT** now appears in the sidebar.

ShabBOT starts in **dry run**: it logs what it would do without touching any device. It stays that way until you choose to go live in step 6.

### 3. Fill in your routines

Open the **Routines** tab. ShabBOT starts you off with routines such as "Standard Friday night", "Standard lunch" and "Yom Kippur", but they're empty until you add devices.

Choose a routine, then choose **Add device** for each row:

- **Devices:** one or more devices that share this schedule.
- **State:** on or off.
- **From** and **Until:** a zman with an offset, like `sunset+18m`, or a clock time, like `11:45pm`.
- **Afterwards:** what to do when the row ends.

Use the **Baseline** routine for anything that applies to every Shabbat and Yom Tov. Meal routines take priority over it while they run. See the [time formats and routine details](docs/reference.md#concepts).

### 4. Check your default rules

The **Default rules** tab chooses a routine for each meal. The starter rules already cover Shabbat night, Yom Tov night, lunch, the baseline and Yom Kippur, so you may only need to add rules for special cases.

**Coming up** on that tab shows what the rules pick for the next few weeks, and the **Calendar** tab shows the full year.

### 5. Rehearse it

Use the **Test** tab to step through the schedule on your real devices. Pick a time range, then choose **Begin test** for each event and mark it **Pass** or **Fail**.

The test really does change your devices, even in dry run. When it ends, they go back to what the schedule wants now, or else to how they were. You can't start a test during Shabbat or Yom Tov. See the [test mode details](docs/reference.md#test-mode).

### 6. Watch one Shabbat, then go live

1. Leave dry run on for one Shabbat. If other automations still run your home, compare what they do with what the **Activity** tab says ShabBOT would have done.
2. Turn off your old Shabbat automations, so they don't compete with ShabBOT. These might be SmartThings routines, Lutron schedules, Node-RED flows, or Home Assistant automations that use `issur_melacha_in_effect`.
3. Choose **Go live** in the banner at the top of the panel.

## Using it

### Change one meal

On the **Calendar** tab, select a meal, then choose a different routine or **Skip this meal**. Your default rules stay as they are.

### Vacation

On the **Vacation** tab, add a pause and choose when it applies:

| Choice | Paused |
|---|---|
| **Pause** | From now until you resume |
| **Pause until…** | From now through the date you pick |
| **Pause from…** | From the date you pick until you resume |
| **Pause from… through…** | For the dates you pick |

While ShabBOT is paused it doesn't run routines or protect devices, and it doesn't play reminders or the Omer. It also ignores choices made for single dates on the calendar. A pause starts at midnight on its first day and ends at midnight after its last. When it ends, ShabBOT puts every device where it should be at that moment, even in the middle of Shabbat. The header turns purple and says **Paused** while a pause is on, and **Resume now** ends it early. The `select.shabbot_mode` entity can also start a pause (from today) or end it (**Normal**).

For early Shabbat in the summer, go to the **Settings** tab and turn on **Start Shabbat early in the summer**. Write routine rows with `candle_lighting` rather than `sunset` if they should move with it.

### Let someone override a device

Protection puts a device back when someone changes it, so give people a way to change it on purpose. On the **Devices** tab, choose **Configure** next to a device and pick a gesture:

| Gesture | Works with |
| --- | --- |
| **Button event** | Zooz and other Z-Wave scene switches, Lutron Pico and RA3 keypads, ZHA and Hue remotes |
| **Flip the switch quickly** | On/off devices such as Caséta, Kasa and Wemo |
| **Keep turning it back** | On/off switches: if someone keeps undoing ShabBOT's correction, their change sticks |

Zooz switches send these events only when scene control is enabled in the device's parameters. See the [override details](docs/reference.md#overrides).

### If ShabBOT stops correcting a device

If a device keeps changing back, ShabBOT eventually stops correcting it, by default after 5 corrections in 10 minutes. The **Devices** tab shows it as **Paused**. Open the device and choose **Resume protection**.

To be told when this happens, choose a notification service on the **Settings** tab.

### Spoken reminders

On the **Reminders** tab, tick **Speak reminders**, choose your speakers and a text-to-speech engine, and save. By default ShabBOT says:

| When | What |
|---|---|
| 60, 30, 15 and 5 minutes before candle lighting | "About an hour until candle lighting, at 6:08." |
| At candle lighting | "It's candle lighting time." |
| The same marks before shkia, once candles are lit | "About fifteen minutes until shkia." |
| 1 minute before shkia | "Shkia is in about a minute. Time to stop all melacha." |
| When Shabbat or Yom Tov ends | "It's motzei Shabbat. Melacha is permitted." |
| On a second Yom Tov night that isn't Shabbat | A countdown to when you may start getting the next meal ready, then "You can start getting the next meal ready now." |

Each reminder has its own switch, minute marks and wording. "Melacha is permitted" is only said when the whole Shabbat or Yom Tov is over, never on a night in the middle of it. If speakers like Sonos start a few seconds late, set **Start early**. The **Coming up** table lists everything for the next ten days. Reminders aren't said late after Home Assistant was down, they're skipped during test mode, and while dry run is on they're only written to the **Activity** tab.

**Speakers.** ShabBOT unmutes the speakers before speaking and, if you set a volume, puts the old volume back afterwards. A Sonos speaker also gets back whatever it was playing. Alexa speakers (through [Alexa Media Player](https://github.com/alandtse/alexa_media_player)) can't play Home Assistant's text-to-speech, so they make the announcement in Alexa's own English voice, then resume their music. A Google speaker that was playing music only resumes it if you install TheFes's [Google Home Resume](https://github.com/TheFes/Google-Home-Resume) script; then turn on **Resume music on Google speakers** under **Settings**, and ShabBOT hands Google speakers to it, which brings back Spotify, radio streams and YouTube Music. The same applies to the Omer.

**Pronunciation.** An English voice spells out Hebrew words it doesn't know. Before a reminder or the Omer goes to an English voice or to Alexa, ShabBOT respells words like shkia, motzei and melacha so they sound right. Hebrew voices get the text as written. Change or add words under **Pronunciation** on the **Reminders** tab, and try a sentence before you save.

The reminders are based on Yehuda Haber's announcements in his [fork of ShabBOT](https://github.com/yehudahaber/ShabBOT).

### Count the Omer

On the **Omer** tab, tick **Announce the Omer every night**, then choose:

- **Read-out:** the full count with the bracha, the count only, or a simple reminder like "Tonight is the 8th night of the Omer" in English or Hebrew. The simple reminder can also say what last night's count was.
- **Nusach:** Edot Hamizrach, Sefard / Chabad, or Ashkenaz, with "בָּעֹמֶר" as an option for Ashkenaz.
- **Time:** a zman with an offset, like `tzeit+5m` or `sunset+44m`, or a clock time like `9pm`.
- **Speakers:** one or more media players, speakers or speaker groups, with an optional volume.
- **Text-to-speech engine:** the engine, language and voice. You can add a second voice to repeat the announcement.

ShabBOT works out each night from the Hebrew calendar. The table of all 49 nights shows what will be said and when, and lets you skip any single night. To skip every Shabbat and Yom Tov night, change **On Shabbat and Yom Tov nights** to **Don't announce**. While dry run is on, the announcement is only written to the **Activity** tab.

The full count and the Hebrew reminder need an engine that speaks Hebrew; the English reminder works with any engine.

#### Hebrew voices

Most Home Assistant installs only have English voices, which can't read Hebrew. Add one of these first:

| Engine | Cost | How to add it | Good to know |
|---|---|---|---|
| [Google Translate](https://my.home-assistant.io/redirect/config_flow_start/?domain=google_translate) | Free, no account | Built into Home Assistant: **Settings › Devices & services › Add integration** | A plainer voice, less accurate with nikud |
| [Reverso](https://my.home-assistant.io/redirect/hacs_repository/?owner=bywciu&repository=Home-Assistant-Custom-Components-ReversoTTS&category=integration) | Free, no account | In HACS: download it, restart, then add it under **Devices & services** | Natural voices (Avri, Hila), but it stops after about 215 characters: fine for **Count only**, too short for the full read-out |
| [Microsoft Azure Speech](https://my.home-assistant.io/redirect/hacs_repository/?owner=pajeronda&repository=microsoft&category=integration) | Azure's free tier is enough | Needs a free Azure account and a Speech key. This HACS integration sets it up from a form; [Home Assistant's own](https://www.home-assistant.io/integrations/microsoft/) needs YAML | The same natural voices, with no length limit |
| [Home Assistant Cloud](https://www.nabucasa.com/) | Subscription | Already there if you subscribe | Includes Avri and Hila |

If no Hebrew engine is set up, the **Omer** tab shows these options with links.

### More than one home

Install ShabBOT separately in each home. To copy your setup, use **Copy between homes** on the **Settings** tab: **Export…** in one home and **Import…** in the other.

## Learn more

- [Reference](docs/reference.md): time formats, how a routine is chosen, overrides, test mode, entities and actions
- [Contributing](CONTRIBUTING.md): development setup, brand images and releases

## Getting help

Open a [GitHub issue](https://github.com/aniceberg/ShabBOT/issues). Tell us your Home Assistant version, your ShabBOT version and what the **Activity** tab shows. If a test failed, **Copy results** on the **Test** tab gives you a summary to paste in.

## License

ShabBOT is licensed under the [GNU General Public License v3.0](LICENSE). The wordmark is drawn from Fredoka (SIL Open Font License).
