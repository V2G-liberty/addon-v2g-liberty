# V2G Liberty add-on

The V2G Liberty add-on delivers full automatic and optimised control over bidirectional charging
of your electric vehicle (EV). Bidirectional charging is also known as Vehicle to Grid (V2G).

_Liberty_ in the name refers to:

- V2G&nbsp;Liberty strives for you to be independent of the make/type of charger & car.

  <span class="sub-text">V2G&nbsp;Liberty currently supports the Wallbox Quasar 1 and the EVtec BiDiPro 10; the charger type is selected in the settings.
  We expect to add more bidirectional chargers over time.</span>

- V2G&nbsp;Liberty strives for you to be independent of power company.

  <span class="sub-text">You can choose any contract but V2G is only relevant for contracts with dynamic
  (e.g. hourly changing) electricity prices.</span>

You can read more about V2G Liberty on [v2g-liberty.eu](https://v2g-liberty.eu/) or [github.com](https://github.com/V2G-liberty/addon-v2g-liberty)

The schedules are optimised to maximise revenues. The optimised schedules
are produced by [FlexMeasures](https://flexmeasures.io/). While the price optimisation already
decreases emissions significantly, you can also choose to take sustainability a step further and optimise for minimising emissions (and still do quite well on savings on charge costs).

## Preparation

Before installing or activation of V2G Liberty, please make sure:

- The charging and discharging with the EV and the charger works properly. Test this with the app or web interface supplied with the charger.
- You have a FlexMeasures account
- You have an electricity contract with dynamic prices (can be added later)
- You have an online calendar<br/>
  A local Home Assistant calendar might be an easy way to start. An online (e.g. iCloud, Google) calendar has the benefit that it can be reached from everywhere and is easily shared with others.

For details see [readme on GitHub](https://github.com/V2G-liberty/addon-v2g-liberty?tab=readme-ov-file#Preparation).

## Installation

The installation of this add-on is pretty straightforward and only needs to be done once.
Later updates will install automatically.

As you see this text in the add-on UI you've probably already
completed steps 1 to 7, if so, skip them.

1. Copy this URL: `https://github.com/V2G-liberty/addon-v2g-liberty.git`
2. In home assistant got to `settings > add-ons`.
3. Hit the big blue button in the bottom right `add-on shop`.
4. Open the menu in the top right with the ⋮-icon and select the option `repositories`.
5. Paste the URL of step 1 and click `ADD`, wait a little and click `Close`.
6. Scroll down to the bottom of the page, the V2G Liberty add-on should be visible there.
   If not, refresh the page. Click the add-on.
7. The add-on page opens, click the `Install` button to install the add-on. This might take
   quite a while as several files have to be copied.
8. Consider activating `Watch dog` and `Automatic update`.
9. Click `Start` to get the V2G Liberty add-on going.<br>
   Have a look at the logs (most right tab on top of the page) to see if all went well.
   The last line should say something like:

   `s6-rc: info: service legacy-services successfully started`.

Now you can move on to the last part: the configuration.

## Configuration

If you've upgraded from an earlier version of V2G Liberty (also with the manual installation) you can normally skip steps 1 to 4.

1. Go to the File Editor add-on `settings > add-ons > File Editor`.
2. Open `configuration.yaml` and add this text:

   ```yaml
   homeassistant:
     packages:
       v2g_pack: !include packages/v2g_liberty/v2g_liberty_package.yaml

   # Loads default set of integrations. Do not remove.
   default_config:
   ```

   - If there is a section `homeassistant` already, just add the lines `packages: ... .yaml` in there.
   - If there is a section `default_config` already, leave it unchanged.

   Don't forget to save your changes.

3. Now restart Home Assistant by going to `settings > system` and in the top
   right click the top right ⏼ menu and select `Restart Home Assistant`.
4. When the restart finished the _V2G&nbsp;Liberty_ menu item in the left menu should be visible, open this by clicking it.
5. Now go to the settings tab (⚙ icon in the blue top-bar)
6. Review all sections of the page and complete the requested information as necessary.<br/>
   Unfortunately for upgrading users from the "Manual installation version", the settings are not automatically copied from the secrets file. But you can copy-paste them here. This is a one-time-only action. With future updates all settings remain un-touched.

## Load balancing

Load balancing is built into V2G Liberty: a fuse guard prevents overloading the electrical connection. It watches the power on the phase(s) the charger is connected to and, when a phase reaches its capacity, lowers the charge power (on too much import) or the discharge power (on too much export) of the charger. The other direction stays free. This lets you set a higher maximum charge power and make more efficient use of the installation. The fuse guard needs the grid connection settings: a power sensor per phase (for example from the DSMR/P1 integration) and the capacity per phase in ampere. Without those it does nothing. It works in whole amperes per phase, so a phase may run up to one ampere over its capacity (4 % on a 25 A fuse) before the guard steps in; a fuse carries that for a long time. It is a software guard inside the add-on; the fuse itself remains the last line of defence. The current limits are shown in the sensor `sensor.fuse_guard_limit`.

The guard can only act on what it sees, so these sensors should update at least every 30 seconds, preferably every few seconds, as a P1 reader does. After a minute without a new reading the guard treats the meter as silent: it keeps a limit it has lowered and holds the charger to at most 70 % of the capacity of its phase(s) until readings return. If the silence lasts a quarter of an hour, you get a notification.

The fuse guard needs a separate sensor per phase for each direction: the power taken from the grid (consumption) and the power fed back (production). V2G Liberty refuses to save a sensor that is chosen more than once; settings stored before that check keep the guard inactive, and the log says so. Does your meter have only one power sensor per phase, which goes negative when you return power? Then do not choose it for both: the two would cancel out, and the guard would take a loaded phase for an idle one. Instead, make two template sensors from it, for example in `configuration.yaml`:

```yaml
template:
  - sensor:
      - name: "Grid consumption L1"
        unit_of_measurement: "W"
        device_class: power
        state_class: measurement
        availability: "{{ has_value('sensor.grid_power_l1') }}"
        state: "{{ [0, states('sensor.grid_power_l1') | float] | max }}"
      - name: "Grid production L1"
        unit_of_measurement: "W"
        device_class: power
        state_class: measurement
        availability: "{{ has_value('sensor.grid_power_l1') }}"
        state: "{{ [0, -(states('sensor.grid_power_l1') | float)] | max }}"
```

Replace `sensor.grid_power_l1` with your own sensor, keep its unit (W or kW), and add such a pair for every phase. If your sensor is positive when you return power, swap the two `state` lines. The `availability` line matters: without it a meter that drops out would read as 0 W instead of unavailable. Restart Home Assistant and choose the new sensors in the grid connection settings.

## Reacting to what the house does

FlexMeasures plans the car's charging ahead. A later release will let the car also react on the spot to what the house does, for example by soaking up an unexpected solar surplus, within *reaction rules* FlexMeasures sends with each schedule. This release only prepares for that: when a schedule carries such rules, `sensor.reaction_setpoint` shows what the car would do, but the charger keeps following the plan. `sensor.charger_settle_time` keeps track of how long your charger takes to follow a new setpoint.

## Tips & tricks

Make your V2G life even more enjoyable!
These are "out of the box" super handy Home Assistant features. These settings are optional but highly recommended.

### Install the HA companion app on your mobile

You can get it from the official app store of your phone platform.
If you’ve added your HA instance and logged in you can manage the charging via the app and,
very conveniently, receive notifications about the charging on you mobile.

### Add additional users

This lets more users (persons in the household) operate the charger. This can be done in HA via `Settings -> Persons -> Add new` and make sure to set the option to login. If the user wants to receive relevant notifications have them also install the companion app and login.

### Make V2G Liberty your default dashboard

To make the V2G Liberty dashboard your default go to `Settings > Dashboards`.
Select the V2G Liberty dashboard row and click the link `SET AS DEFAULT IN THIS DEVICE`.

### Get access to V2G Liberty from outside your home network

By default, your Home Assistant can only be reached from within your home network. So when away from home you cannot access V2G Liberty. Having said that, you probably can set calendar reservations if you use an online calendar.

Anyway, remote access is nice, here's <a href="https://github.com/V2G-liberty/addon-v2g-liberty/blob/main/v2g-liberty/docs/remote_support.md" target="_blank">step-by-step guide to configure remote access</a> ⧉.

#### Happy 🚘 ← ⚡ → 🏡 charging!

## Need help / got questions?

You have several options to get help or your questions answered:

- Get <a href="https://github.com/V2G-liberty/addon-v2g-liberty/blob/main/v2g-liberty/docs/remote_support.md" target="_blank">remote (live) support from the V2G Liberty team</a> ⧉.
- The [Home Assistant Community Add-ons Discord chat server][discord] for add-on
  support and feature requests.
- The [Home Assistant Discord chat server][discord-ha] for general Home
  Assistant discussions and questions.

You could also [open an issue][issue] on GitHub.

## Changelog & Releases

This repository keeps a change log using [GitHub's releases][releases]
functionality. In Home Assistant a notification is shown when a new version is available.
We advise you to keep the software up to date.

Releases are based on [Semantic Versioning][semver], and use the format
of `MAJOR.MINOR.PATCH`. In a nutshell, the version will be incremented
based on the following:

- `MAJOR`: Incompatible or major changes.
- `MINOR`: Backwards-compatible new features and enhancements.
- `PATCH`: Backwards-compatible bugfixes and package updates.

## Authors & contributors

This repository is created by Ard Jonker, [Seita B.V.](https://github.com/seitabv) and
[Ronald Pijnacker](https://github.com/rhpijnacker).

## License

This project is available under two licenses:

- AGPL-3.0 (Open Source): Free for open source and non-commercial use. See the LICENSE.md file for details.
- Commercial License: Required for proprietary or closed-source use. See the COMMERCIAL_LICENSE.md file for terms and conditions.

Which license applies to you?

Use the AGPL-3.0 if you are an open source project or individual developer.
If you intend to **use V2G Liberty for commercial purposes**, you must obtain a commercial license from the copyright holder.

For commercial licensing inquiries, please contact us. Contact details can be found in the COMMERCIAL_LICENSE.md.


### Third-Party Open Source Components

The V2G Liberty add-on is based upon the AppDaemon add-on by Franck Nijhof:

MIT License

Copyright (c) 2021 - 2024 Franck Nijhof

Permission is hereby granted, free of charge, to any person obtaining a copy of
this software and associated documentation files (the "Software"), to deal in
the Software without restriction, including without limitation the rights to use,
copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the
Software, and to permit persons to whom the Software is furnished to do so,
subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED,
INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR
PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE
USE OR OTHER DEALINGS IN THE SOFTWARE.

[addon-badge]: https://my.home-assistant.io/badges/supervisor_addon.svg
[alpine-packages]: https://pkgs.alpinelinux.org/packages
[v2g-liberty]: https://v2g-liberty.eu
[discord-ha]: https://discord.gg/c5DvZ4e
[discord]: https://discord.me/hassioaddons
[issue]: https://github.com/V2G-liberty/addon-v2g-liberty/issues
[python-packages]: https://pypi.org/
[releases]: https://github.com/V2G-liberty/addon-v2g-liberty/releases
[semver]: http://semver.org/spec/v2.0.0.htm

<!--
<style>
  body {
    max-width: 50em;
    margin: 4em;
  }
  span.sub-text {
     font-size: 90%;
     color: #797979;
  }
</style>
-->
