# Changelog of all releases

A separate [changelog for only the current release](CHANGELOG.md) is available to keep things readable.
That file also contains possible changes that the next release might include.

## 0.9.3 (unreleased)

### Added

- 🚀 FEAT: Give control of the Quasar to the Wallbox app, and take it back (#622)

### Fixed

- 🪲 BUG: A Wallbox Quasar that reports 7600 W (set to 32 A) was refused at every start (#615)
- 🪲 BUG: Settings: Stop gave an error; it is now in a menu with Reset, Restart is gone (#619)
- 🪲 BUG: The Quasar no longer charges by itself when a car is plugged in during Pause (#620)
- 🪲 BUG: Pause while the car's SoC was being read gave a false charger error (#620)
- 🪲 BUG: A restart during Pause with the car plugged in no longer switches to Automatic (#622)
- 🪲 BUG: Another supplier's prices now also show on the charger's FlexMeasures page (#624)
- 🪲 BUG: Port 5050 (AppDaemon, no password) was open on the network; now closed by default (#625)
- 🪲 BUG: The grid connection card wrongly said that monitoring was paused (#626)
- 🪲 BUG: The grid connection card did not show a power limit when a sensor had a problem (#626)
- 🪲 BUG: Adding a meter reading sensor booked its whole reading as energy of 5 minutes (#627)
- 🪲 BUG: The Nissan Leaf monitor stopped after one warning, and warned wrongly after a trip (#628)

## 0.9.2 (unreleased)

### Added

- 🚀 FEAT: Generic Dutch contract: schedules use your contract's prices from 2027 (#561, #562, #600)
- 🚀 FEAT: A notification when the charger does not charge a car below its minimum SoC (#567)
- 🚀 FEAT: Schedules plan around house and solar forecasts where feed-in pays less (#566, #581)
- 🚀 FEAT: Schedules keep the whole home within the capacity of its connection (#569)
- 🚀 FEAT: Log to FlexMeasures how the reaction rules would steer the charger (#605)
- 🚀 FEAT: Frank Energie (with or without feed-in bonus) and Zonneplan as suppliers (#606, #607)

### Fixed

- 🪲 BUG: Purchase costs or VAT saved empty stopped V2G Liberty at every start (#562)
- 🪲 BUG: A missing or unavailable solar or grid sensor gave 0 or an old value, not a gap (#563)
- 🪲 BUG: Stop and Automatic in quick succession could leave the charger wrongly set (#568, #592)
- 🪲 BUG: A solar panel added or changed while running was only measured after a restart (#570)
- 🪲 BUG: Calendar: five fixes for start-up, odd items and failing servers (#572, #575, #586, #604)
- 🪲 BUG: Charging to the minimum SoC could fail to start, e.g. after saving a setting (#578)
- 🪲 BUG: Phase detection: overload risk, failing kW meters, a wrong phase saved (#579, #580, #595)
- 🪲 BUG: A password or a calendar URL with credentials could end up in the log (#585, #596)
- 🪲 BUG: FlexMeasures not reachable at start-up meant no schedules until a restart (#587)
- 🪲 BUG: No reminder when the generic Dutch contract had purchase costs of 0 (#589)
- 🪲 BUG: The charge power per 5 minutes booked the time before a change at the new power (#594)
- 🪲 BUG: Reaction rules are read from their curve, and a silent meter warns once (#597)
- 🪲 BUG: A typed decimal point could vanish, and cards missed saves after a view switch (#598)
- 🪲 BUG: After a restart while charging, the fuse guard briefly held the charger too low (#601)
- 🪲 BUG: After a restart, charge history missed the charger's power and state for a while (#602)

### Changed

- ⬆️ Bump card-mod to 3.4.6, and version its URL so browsers load the update (#573)
- ⬆️ Bump flexmeasures-client to 0.11.0 (#577)
- 🛠️ REFACTOR: Find tomorrow's prices by source type, not source ID (#608)

## 0.9.1 2026-12-17

### Added

- 🚀 FEAT: Built-in load balancing per phase, also for 3-phase connections (#524, #553, #555, #556)
- 🚀 FEAT: Prepared for reaction rules in schedules: computed, not yet acted on (#529, #530)
- 🚀 FEAT: Measurements go to FlexMeasures every five minutes instead of hourly (#528)
- 🚀 FEAT: A sensor shows how long the charger takes to follow a new setpoint (#532)

### Fixed

- 🪲 BUG: A grid or solar sensor that appeared after start-up was read as kW (#524)
- 🪲 BUG: A setpoint that failed to reach the charger was not sent again (#554)
- 🪲 BUG: After a restart the settings cards sometimes could not reach V2G Liberty (#557)
- 🪲 BUG: After a restart a car below its minimum SoC was not charged and got no schedule (#564)
- 🪲 BUG: A boost to the minimum SoC that does not get the car charging is sent again (#564)
- 🪲 BUG: The grid connection card flagged a power sensor standing still at 0 W as faulty (#565)

### Removed

- 🛠️ The Modbus-proxy load balancer; its users: check charger host and grid connection (#525, #541)

### Changed

- 🛠️ Cards show the grid connection's power limit, not load balancer advice (#527)
- ⬆️ Bump flexmeasures-client to 0.10.0 (#552)

## 0.9.0 2026-10-13

### Fixed

- 🪲 BUG: Every start logged a traceback from the reference price fetch (#519)
- 🪲 BUG: The charger dialog accepted powers outside the charger's limits (#518)
- 🪲 BUG: After a restart, the UI cards (car, grid, solar panel) can not reach backend (#517)
- 🪲 BUG: A charger fault could leave the charger on Stop after recovery (#516)
- 🪲 BUG: Missing admin's phone; no message to user and critical notifications lost (#514)
- 🪲 BUG: The charger's phase was not sent to FlexMeasures, unlike that of solar panels (#513)
- 🪲 BUG: When a schedule ran out without a new one the car could go on (dis)charging unasked (#512)
- 🪲 BUG: A recovered charger could still be reported as unreachable (#511)
- 🪲 BUG: A new optimisation mode (price / emissions) only took effect at the next restart (#510)
- 🪲 BUG: An empty FlexMeasures password or a doubled https:// stopped the app from starting (#508)
- 🪲 BUG: A reservation or SoC change arriving while fetching a schedule was ignored (#508)
- 🪲 BUG: For five minutes after a restart the schedule did not know the calendar reservations (#508)
- 🪲 BUG: Orphaned charging timers overrule later schedules and the Charge/Discharge buttons (#507)
- 🪲 BUG: A refused discharge below the minimum SoC also stopped the boost to that minimum (#507)
- 🪲 BUG: After an add-on update the browser keeps serving the old cards (#506)
- 🪲 BUG: Saving charger settings stopped halfway when a power had to be clamped (#504)
- 🪲 BUG: Settings could be lost when the settings file was damaged (#503)
- 🪲 BUG: The app fails to start on unknow new entity (#500)
- 🪲 BUG: Home Assistant restarts rais false alarms about settings / add-on (#501)
- 🪲 BUG: "Battery at max SoC" notification reports the wrong range after a restart (#469)
- 🪲 BUG: Fix db schema validation (#470)
- 🪲 BUG: Paused app lets the charger charge the car to full on reconnect (#480, #481)
- 🪲 BUG: Guard the max-SoC notification against a non-numeric new SoC (#483)
- 🪲 BUG: Fix ttl-based notification clearing (unpack AppDaemon's kwargs dict) - (#484)
- 🪲 BUG: Fix grid connection save fm gate - (#485)
- 🪲 BUG: FlexMeasures connection wrongly shows "Error" when a single sensor's data is rejected (#486)
- 🪲 BUG: Turning off "use other than default server" still tests against the configured URL (#494)


### Added

- 🚀 FEAT: Residential load per phase (#471)
- 🚀 FEAT: Warn negative grid power (#472)
- 🚀 FEAT: Live reregister grid listeners (#473)
- 🚀 FEAT: Aggregate import/export meter energy from the meter registers to FlexMeasures (#487)
- 🚀 FEAT: Grid connection redesign (#488)
- 🚀 FEAT: Support for the EVtec BiDiPro 10 charger (#482, #496, #497, #498)
- 🚀 FEAT: All car settings in one dialog + unregistered car pauses automatic charging (#478, #502)
- 🚀 FEAT: FM stores the scheduled aggregate consumption and production on the Mains Connection (#495)
- 🚀 FEAT: Recover automatically once an unusable charger is back (#499)

### Changed

- Explain the 'charger phase not set' warning and keep it in sync (#474)
- ⬆️ Bump flexmeasures-client to 0.9.5 (#489)
- ⬆️ Bump flexmeasures-client to 0.9.6 (#508)
- 🛠️ Harden shared Modbus client: retries=0 and 10s timeout - (#490)
- 🛠️ Refactoring: Share the identical methods of the two charger drivers in the base class (#504)


## 0.8.2 2026-06-19

### Fixed

- 🪲 BUG: Handle float values from the total power sensor in the load balancer (#465, thanks @sin7ek)

### Changed

- 🛠️ Refactor: Rename FlexMeasures "Main Connection" asset to "Mains Connection" (#466)

## 0.8.1 2026-06-12

### Fixed

- 🪲 BUG: Fix perpetual database is lock + Accept FM HTTP 202 when posting sensor data (#453)
- 🪲 BUG: Fix broken UI (ha-xyz elements) on HA 2026.5+ (#452)
- 🪲 BUG: Reduce excessive FM schedule requests on SoC changes (#446)
- 🪲 BUG: Fix orphaned schedule timers overriding charge mode changes (#444)
- 🪲 BUG: Fix ping card toast not showing after mwc-snackbar to ha-toast migration (#443)

### Added

- 🚀 FEAT: Pass SoC sensor ID in flex-model (#440)
- 🚀 FEAT: grid pv monitoring (#450)

### Changed

- 🛠️ Refactor: Exclude dev-only files (dev_tools, tests, dev config) from the production add-on image (#455, #457)
- 🛠️ Refactor: Quieter add-on startup — copy without per-file logging and report each step (#455)
- 🛠️ Refactor: Migrate to python logging (#448)
- 🛠️ Refactor: make AppDaemon timer-API usage consistently async in main_app (#445)
- 🛠️ Refactor: Increase FM data send frequency from daily to hourly (#441)



## 0.8.0 2026-04-09

### Fixed

- 🪲 BUG: Fix charge power deviation log flooding (#436)
- 🪲 BUG: Improve test notification with sound feedback buttons (#434)
- 🪲 BUG: Fix set next action timer (#429)
- 🪲 BUG: Fix Android critical notifications not playing alarm sound (#426)
- 🪲 BUG: Fix DST-related flatline prices by migrating from pytz to zoneinfo (#425)

### Added

- 🚀 FEAT: Extend insights (#420, #423, #430)

### Changed

- 🛠️ Refactor: Reduce event bus slow listener log noise (#437)
- 🛠️ Refactor: centralise async timer API usage (#432)
- ⬆️ Bump flexmeasures-client from 0.7.0 to 0.8.1 (#422)

## 0.7.6 2026-03-09

### Fixed

- 🪲 BUG: Fix settings cards dialogs broken in HA 2026.3 due to dialog API migration (#411, #412)
- 🪲 BUG: Fix schedule request flooding when previous request is lost (#410)
- 🪲 BUG: Fix crash on partial Modbus response (#409)
- 🪲 BUG: Unavailable charge power not handled (#408)
- 🪲 BUG: Gap in chartlines between fixed and forecast (#403)
- 🪲 BUG: Fixed failing "no prices" notification (#402)

### Added

- 🚀 FEAT: Log ha version at startup to FM (#418)

### Changed

- 🛠️ Refactoring: Made storing settings more robust (#406)

## 0.7.5 2026-02-15

### Fixed

- 🪲 BUG: Charge and Discharge function sometimes slow or failing (#371)

### Added

### Changed

## 0.7.4 2026-02-04

### Fixed

- PR: Fix fm data importer initialise (#397)

### Added

### Changed

## 0.7.3 2026-01-31

### Fixed

- 🪲 BUG: Chart shows SoC prediction line even if there is no schedule (#389)
- 🪲 BUG: Domain exception during Notifier initialisation causing startup failures (#385)
- 🪲 BUG: Monitoring for error state failed to notify (#369)
- 🪲 BUG: Calculation of the expected SoC incorrect (#374)

### Added

- 🚀 FEAT: Be able to use hostname instead of only IP-address for charger host in UI (#380)
- 🚀 PR: Show price forecasts in chart as dotted line (#392)

### Changed

- Bumped pymodbus library to 3.11.4 (#373)
- 🚀 FEAT: loadbalancer instructions for entities inline HA 2026 requierments (#387)

## 0.7.2 2025-12-23

### Fixed

- 🪲 UI Bug: Table borders are appearing where they shouldn’t.(#366)

### Added

### Changed

- 🛠️ Refactoring: Fix legacy template sensor definitions (#362)
- 🛠️ Refactoring: Improve loadbalancer (#356)

## 0.7.1 2025-10-29

### Fixed

- 🪲 BUG: No realisation available in UI due to no data sent to FM (#349)
- 🪲 BUG: Car starts charging after reconnect while charge mode is 'Paused'(#347)
- 🪲 BUG: The "No new schedules available" message in the UI remains even if no car connected (#24)
- 🪲 BUG: Forced charge not always working (#337)
- 🪲 BUG: Calendar reservations wrongly visualised in chart (#335)

### Added

- 🚀 Feature request: Add notification when connecting car while chargemode is Pause (#339)
- 🚀 Feature Request: Add "sent test notification" to admin dialog (#333)
- 🚀 Feature Request: Add notification on main screen if settings are incompleet/incorrect (#324)

### Changed

- 🛠️ Refactoring: Integrate none-released-version 0.6.2 changes to octopus_price-data_manager module (#344)
- 🛠️ Refactoring: Add commercial license (#331)

## 0.7.0 2025-09-23

### Fixed

- 🪲 BUG: Appearance of buttons in settings dialogs is broken (#313)
- 🪲 BUG: Height of SoC % box too high (#301)
- 🪲 BUG: Text above calendar events has error (#299)

### Added

### Changed

- 🚀 Feature Request: Prepare for dynamic prices per 15 min (#314)
- ⬆️ Bump AppDaemon to version 4.5 (#278)
- Change getting prices in octopus_price_data_manager to hourly (#123)
- ⬆️ Bump FlexMeasures client to 0.7.0 (#304)

## 0.6.1 2025-06-27

### Fixed

- 🪲 BUG: Logging version_number to FM fails (#293)
- 🪲 BUG: Load balancer produces errors in log (#290)
- 🪲 MINOR BUGS (#288)
- 🪲 BUG: The max-charge power setting of V2G Liberty is overruled by FM asset setting (#279)
- 🪲 BUG: Check for max power incorrect (#276)
- 🪲 BUG: Quickly switching between charge mode automatic and other results in schedule being followed (#260)
- 🪲 BUG: When connecting during a calendar reservation period, the "target cannot be reached" process kicks in while it should not (#261)
- 🪲 BUG: fluctuating charging around min-soc (#259)

### Added

### Changed

- 🛠️ Refactoring: Make logging of DataMonitor module less verbose (#295)
- 🛠️ Refactoring: Use FlexMeasures relaxation (instead of V2G Liberty version) (#264)
- 🛠️ Refactoring: Reduce number of pylint problems. (#281)
- 🛠️ Refactoring: Use event-bus instead of HA entities (#265)
- ⬆️ BUMP base-x version to 3.0.11 (#274)
- 🛠️ Refactoring: Separate notification functionality from V2G Liberty module (#266)

## 0.6.0 2025-04-04

### Fixed

- 🪲 BUG: When boosting for min-soc and this is reached, software hangs, no new schedule is requested. (#247)
- 🪲 BUG: Too often "No new schedules". This includes relaxed scheduling. (#250)

### Added

- 🚀 Feature Request: Load-balancer function (Unnumbered)
- 🚀 Feature Request: 'Discarge now' button. (#240)

### Changed

- 🚀 Feature Request: Make default % for calendar item the schedule upper limit setting (#244)
  This includes the option to set a target in km.
- ⬆️ Bump PyModbus library to v3.8.5

## 0.5.3 2025-03-06

### Fixed

- None

### Added

- None

### Changed

- Changed default url for the FlexMeasures cloud service from `https://seita.energy` to `https://ems.seita.energy`. This includes automated update of this setting for current clients.

## 0.5.2 2025-02-19

### Fixed

- 🪲 BUG: Build problems due to updated `build-base` and `patches`.

### Added

- None

### Changed

- None

## 0.5.1 2025-02-05

### Fixed

- Build in extra safeguards not to accept a None or 0 value for the SoC (unnumbered)
- Removed annoying log statement that flooded the logging (unnumbered)

## 0.5.0 2025-02-04

### Fixed

- 🪲 BUG: "no schedule available" not correctly reset (#219)
- 🪲 BUG: No schedule leads to incorrect 'Not connected' notification (#224)
- 🪲 BUG: No new schedule notification text and layout (#227)

### Added

- None

### Changed

- Feature Request: Make ping card look & feel compliant with HA snackbar (#199)
- Feature Request: New frontend for settings page (unnumbered)
- ⬆️ Bump PyModbus library to v3.8.3

## 0.4.6 2025-01-17

### Fixed

- 🔥 HOTFIX of the 🔥 HOTFIX. Caldav all-day event problem fixed (unnumbered)

## 0.4.5 2025-01-16

### Fixed

- 🔥 HOTFIX: 🪲 BUG: Local calendar events date parsing always results in all_day events (#210)

## 0.4.4 2024-12-19

### Fixed

- 🔥 HOTFIX: Problem with sensors for chart lines, disconnect detection (#196)

## 0.4.3 2024-12-19

### Fixed

- 🪲 BUG: During Max charge the power sometimes is set to 0 (#152)
- 🪲 BUG: Local Home Assistant calendar only triggers changed event on first upcoming calendar item (#167)
- 🪲 BUG: Alert for negative prices not working correctly (#169)
- 🪲 BUG: Detection of charger crash not 100% accurate (#179)<br/>
  Includes Bump of pyModbus library to 3.8.0
- 🪲 BUG: Cost data blinking at startup (#181)
- Custom cards bug in HA (#189)
- 🪲 BUG: Max charge not working correct (#194)

### Added

- Feature Request: Notify user when at the end of a calendar item the car is not connected (#158)
- Feature Request: Add history to V2G Liberty entities (#176)
- Feature request: Add "unknown" state to real_charge_power and car_state_of_charge sensors (#170)
- Feature Request: Add 'Alive since' to UI (#182)

### Changed

- 🛠️ REFACTOR: Use sections precision mode for card sizes in UI for a.o. `Automatic`, `Charge now` and `Pause` buttons (#147)
- ⬆️ Bump caldav library to 1.4.0 (#180)

## 0.4.2 2024-11-25

### Fixed

- 🪲 BUG-FIX release 0.4.2: Amber price data does not get sent (#173)

## 0.4.1 2024-11-07

### Fixed

- 🪲 BUG-FIX release 0.4.1: Better cleanup of the old renamed v2g-liberty folder.

## 0.4.0 2024-11-04

### Added

- Do not (dis-)charge during calendar item (#41)

### Changed

- Feature Request: Make chart two columns wide on desktop (#128).
- 🛠️ REFACTOR: rename folder v2g-liberty to v2g_liberty, general refactor of data_monitor.py
- Feature Request: Make allowed range for min / max soc settings wider (#139).

### Fixed

- 🪲 BUG: Alert in UI for "Price and/or emission data incomplete" never shown (#130)
- 🪲 BUG: Legend of chart not clickable #141

### Removed

- Template sensor for timezone, old unused code (unnumbered).

## 0.3.3 2024-10-17

### Fixed

- 🪲 BUG: admin_mobile name select is changing several times per second #124

## 0.3.2 2024-10-16

### Added

- FEATURE: Strip leading and trailing whitespace from user input (#96)
- Documentation for getting remote access / remote support (#104)

### Fixed

- 🪲 BUG: Timeout on \_\_force_get_register on modbus_evse_client not handled (#98)
- 🪲 BUG: Changelog not available from add-on screen in HA (un-numbered)
- 🩹 PATCH: Delay start time of getting prices (#117)

### Changed

- 🛠️ FR: Charge mode "Off" is renamed to "Pause" and now keeps polling the charger (#100)
- 🛠️ FR: Make getting prices more robust (#115)
- TECH: Use get_plugin_config() instead of template sensor TZ in package.yaml (#103)
- TECH: Add "initialised" attribute to settings entities (=preparation for UI improvements) #113
- REFACTOR: Restructure code in set_next_action (#108)
- Bumped flexmeasures_client library to version 0.2.4 (#110)

### Removed

- None

## 0.3.1 2024-09-25

### Added

- None

### Fixed

- 🪲 BUG: Price and emission data for tomorrow does not get loaded. #92

### Changed

- None

### Removed

- None

## 0.3.0 2024-09-20

### Added

- An expected SoC line (dashed) in the chart for "Max charge now".

### Fixed

🪲 Bugfixes:

- 'Reduce max(dis-) charge power' setting not preserved (#71)
- Too frequent fluctuating (scheduled) charge power (#74)
- Sometimes the SoC does not get renewed after car gets connected (#77)
- Notification "retry getting EPEX prices" not sent when call completly fails (#79)

### Changed

- Use flexmeasures_client python library for all calls to FM
  This makes getting schedules and other data (much) faster.
- Made python dependencies in Dockerfile versionless.
- Renamed set_fm_data to data_monitor
  This reflects its function better now that all data is sent through the fm_client.

### Removed

- None

## 0.2.0 2024-08-28

### Added

- Support for Octopus Energy Agile contracts (GB).
- Make UI "on hold" when car is disconnected (#60)

### Fixed

- BUG: in get_fm_data the get_app call to v2g_liberty module is not awaited (#65)
- BUG: sending data to FM is broken (#63)

### Changed

- ⬆️ Update ghcr.io/hassio-addons/base Docker tag to v15.0.9

### Removed

- None

## 0.1.14 2024-08-21

### Added

- None

### Fixed

- Bug #57: Calendar can now handle all-day events.
- Bug (Unnumbered): Better handle empty calendar
- Bug (unnumbered): More robust cancel_listener

### Changed

- None

### Removed

- None

## 0.1.13 2024-08-19

### Added

- Re-introduced the option for self-provided price data for Amber Energy. This is based on the (deprecated) 'HA Manual install' repository (Issue #51).

### Fixed

- Bug (not numbered) that prevented the stats from showing properly in th UI if the charged energy is 0 (first day at least). Division by zero.

### Changed

- Yet another try to improve the stability of the modbus connection.
  It seems to have good results, but we'll have to wait and see how it preforms. "Testing" this is really difficult / time-consuming. It has run for several days in 'production' 🤞 (Issue #48).<br/>
  This action also strongly simplified the modbus related code:
  - Removed mechanism to prevent 'parallel calls' to charger
  - Removed closing the connection after every call
- Upgraded (the L&F of) the chart:
  - The chart is now larger (taller).
  - The zoom/pan function has been replaced by a unit of measure, '¢ent/kWh.'
  - Prices now align with the grid lines, which are less "dotty."
  - A separate line for the 'Sell price' (also known as production price, feed-in price, or 'teruglever prijs' in Dutch) has been added. This is in preparation for the abolition of the Tax Arrangement (Salderingsregeling) in the Dutch market, where currently, the Buy and Sell prices are always the same.
  - The price lines are now purple/pink for a fresher look.
  - The line-color is dynamic: the Sell line turns red when negative, and the Buy line turns green.
  - A legend has been added.
  - One can now toggle the visibility of individual lines in the chart by clicking on the legend. For example, the Emissions line is hidden. The Sell price and Emissions are hidden by default.

- Bumped ApexCharts-Card to version 2.1.2.
- Improve charger-state storage and handling (Issue #50)

### Removed

- None.

## 0.1.12 - 2024-07-15

### Added

- A function to restart V2G Liberty on the settings view and referenced this in the "how to fix the communication
  fault instructions".

### Fixed

- Improved detection of communication failure with charger (#43)
- Fixed "mistake" whereby the Admin mobile user setting was not used correctly.

### Changed

- Replaced `try - except` for code by `is None` test for code that calls methods in other modules. The caught exception
  was too wide and caught all (underlying) exceptions also from the other modules. This prevented propper debugging.

### Removed

- None.

## 0.1.11 - 2024-07-03

### Added

- Take multiple calendar items into account for the schedule (#36)
- Show all calendar items in graph
- Notify users of "car still connected during calendar item duration, want to: Keep or Dismiss?"
  - if Dismiss: strikethrough in list of items, remove from graph and ask for new schedule.
  - if Keep: show normal and keep same schedule
- Remove location/timezone from secrets (#16)

### Fixed

- Minor fix: await fm_client close()
- Handle installation of V2G Liberty in combination with other (HACS) resources.
  E.g. lovelace mode set to 'storage' so V2G Liberty can work with other HACS resources
- Minor fixes in fm_get_data module

### Changed

- None

### Removed

- Date-time from feedback on FM TEST button in settings page.

## 0.1.10 - 2024-06-21

### Added

- None

### Fixed

- Make charger-has-crashend-notification not critical when no car is connected (#31)
  This is hard to test as the real hardware reacts differently than the charger mock, it has been running on the test
  environment for a couple of days. Not so much on real hardware.

### Changed

- None

### Removed

- None

## 0.1.9 - 2024-06-13

### Added

- None

### Fixed

- None.

### Changed

- Getting sensor_id's from FM instead of through UI (#34)
- Introduced flexmeasures_client python library for stability and reduction of code complexity.
- Minor improvements in documentation.
- Made setting options in a select more robust

### Removed

- Temporary removed the option "self_provided" for energy prices as users for this functionality use another repository.

## 0.1.8 - 2024-06-11

### Added

- Added `try - except` across all code for calling other modules to increase stability.

### Fixed

- Bug: Local calendar only works if one calendar is present (#32).

### Changed

- None

### Removed

- None

## 0.1.7 - 2024-06-07

### Added

- None

### Fixed

- Bug: Integration calendar not populated in settings screen (#27).
  Temporary fix, removed input select. Only one local calendar is supported now.

### Changed

- None

### Removed

- None

## 0.1.6 - 2024-06-06

### Added

- None

### Fixed

- Bug: Reset to factory defaults (#28).

### Changed

- None

### Removed

- (Temporarily) removed ping to flexmeasures as it seems to overload the client is some cases. Needs research

## 0.1.5 - 2024-06-06

### Added

- None

### Fixed

- Bug: Settings get lost (#25)
- Bug: flexmeasures ping increased timer was not canceled correctly (no await).

### Changed

- Set production mode to true in appdaemon.yaml

### Removed

- None

## 0.1.4 - 2024-06-03

### Added

- Added nl_greenchoice to the list of possible energy providers.

### Fixed

- Bug fix: SoC above 100% (#21) due to wrong roundtrip efficiency (85 instead of 0.85)
- Bug: Energy provider and optimisation mode not changing in UI when setting have changed (a restart was needed)
- Bug: An empty settings file lead to errors and crashed V2G Liberty. Made more robust.
- Bug: If no devices are registered for notifications, V2G Liberty stopped initialising.

### Changed

- Documentation on URL changed flexmeasures.seita.nl to seita.energy

### Removed

- None

## 0.1.3 - 2024-06-03

### Added

- None

### Fixed

- Bug fix: SoC does not get updated in UI (#19)

### Changed

- None

### Removed

- None

## 0.1.2 - 2024-05-31

### Added

- Instructions for editing `secrets.yaml` to the docs.md file.
- Corrected versionnumber in UI.

### Fixed

- None

### Changed

- None

### Removed

- None

## 0.1.1 - 2024-05-28

### Added

- None

### Fixed

- Fixed issue 14: Notification config not loading correctly.
- Fixed a minor bug where writing empty initial settings file lead to errors.
- Fixed a minor bug in \_\_handle_charger_state_change for case where old state is None.
-

### Changed

- None

### Removed

-

## 0.1.0 - 2024-05-28

### Added

- None

### Fixed

- Setting charge mode to 'Off' not stopping charging
- Key-error on failed auth request in get_fm_data
- Improved handling of charger crashes. Restored high-priority message.
- Handle rare case where system would not restart after re-connect

### Changed

- Move configuration from secrets.yaml to add-on configuration (#5)
- Bumped docker ghcr.io/hassio-addons/base to15.0.8
- Bumped docker python3-dev and python3 to 3.11.9-r0
- Legal notice of Wallbox moved from wallbox_registers.yaml to modbus_evse_client.py

### Removed

-

## 0.0.2 - 2024-04-05

### Added

- None

### Fixed

- #6-bug-notification-for-no-schedule-does-not-get-send

### Changed

- None

### Removed

- Nothing

## 0.0.1 - 2024-04-04

This is the initial version

### Added

- The add-on is based on / wraps https://github.com/V2G-liberty/HA-manual-install

### Fixed

- None

### Changed

- Everything ;-)

### Removed

- Nothing

## Format

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
