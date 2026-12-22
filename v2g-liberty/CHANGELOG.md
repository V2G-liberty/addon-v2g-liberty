# After updating

1. **On the generic Dutch contract? Check your purchase costs, VAT and feed-in payment.**<br>
   From 1 January the schedule uses them: with purchase costs of 0, taking power from the grid
   looks as cheap as feeding it in, and V2G Liberty charges and discharges the car at a loss.
   Under *Electricity contract* in V2G Liberty's settings, enter as *Purchase costs* your
   supplier's fee plus the energy tax per kWh, excluding VAT, then the VAT percentage. As
   *Feed-in payment*, enter what your supplier pays on top of the market price per kWh you feed
   in, or a negative amount if it withholds one (feed-in costs).
2. **Restart Home Assistant once**<br>
   Only then does Home Assistant see the new entities; restarting the app alone is not enough.
3. **Set up your grid connection.**<br>
   In V2G Liberty's settings, if *Grid connection* shows "Not fully set up", click *Fix this*.
   Enter the capacity per phase (the value of your main fuse, usually 25 A or 35 A) and
   choose your charger's phase. Until then, charging is not limited to your connection's capacity.
4. **Used the load balancer?**<br>
   Check the host name or IP address under *Charger*: it should now be the address of the charger
   itself. Then set up your grid connection (step 3). Until you do, there is no limit at all, not
   even the load balancer's.

# What's changed?

## 0.9.2 (unreleased)

### Added

- 🚀 FEAT: Generic Dutch contract: markup and VAT count in the schedule from 2027 (#561, #562)
- 🚀 FEAT: A notification when the charger does not charge a car below its minimum SoC (#567)
- 🚀 FEAT: Schedules plan around house and solar forecasts where feed-in pays less (#566, #581)
- 🚀 FEAT: Schedules keep the whole home within the capacity of its connection (#569)
- 🚀 FEAT: Generic Dutch contract: a feed-in payment or fee per kWh counts from 2027 (#600)

### Fixed

- 🪲 BUG: A markup or VAT saved empty stopped V2G Liberty at every start (#562)
- 🪲 BUG: A missing or unavailable solar or grid sensor gave 0 or an old value, not a gap (#563)
- 🪲 BUG: Stop and then Automatic in quick succession could leave the charger not driven (#568)
- 🪲 BUG: A solar panel added or changed while running was only measured after a restart (#570)
- 🪲 BUG: After a start, the first schedule could miss the reservations in an HA calendar (#572)
- 🪲 BUG: A calendar item with an apostrophe or & asked for a new schedule every 5 minutes (#575)
- 🪲 BUG: Charging to the minimum SoC could fail to start, e.g. after saving a setting (#578)
- 🪲 BUG: Detecting the charger's phase tested at full power and could overload a phase (#579)
- 🪲 BUG: Phase detection's discharge check passed on the charge test, and kW meters failed (#580)
- 🪲 BUG: Setting up a CalDAV calendar wrote its password to the log (#585)
- 🪲 BUG: A calendar item without an end time, or a missing calendar, stopped V2G Liberty (#586)
- 🪲 BUG: A CalDAV server that stopped answering could freeze V2G Liberty (#586)
- 🪲 BUG: FlexMeasures not reachable at start-up meant no schedules until a restart (#587)
- 🪲 BUG: No reminder when the generic Dutch contract had a markup of 0 (#589)
- 🪲 BUG: Stop and Automatic in quick succession could leave the charger in the wrong mode (#592)
- 🪲 BUG: The charge power per 5 minutes booked the time before a change at the new power (#594)
- 🪲 BUG: Phase detection could save a wrong phase, or one nobody chose to save (#595)
- 🪲 BUG: A password or a calendar URL with credentials could end up in the log (#596)
- 🪲 BUG: Reaction rules are read from their curve, and a silent meter warns once (#597)
- 🪲 BUG: A typed decimal point could vanish, and cards missed saves after a view switch (#598)
- 🪲 BUG: After a restart while charging, the fuse guard briefly held the charger too low (#601)
- 🪲 BUG: After a restart, charge history missed the charger's power and state for a while (#602)

### Changed

- ⬆️ Bump card-mod to 3.4.6, and version its URL so browsers load the update (#573)
- ⬆️ Bump flexmeasures-client to 0.11.0 (#577)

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

## Complete changelog of all releases

To keep things readable here a separate document is maintained
with [the complete list of all changes for all past releases](changelog_of_all_releases.md).


&nbsp;
