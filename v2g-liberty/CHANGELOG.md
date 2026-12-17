# After updating

1. **Restart Home Assistant once**<br>
   Only then does Home Assistant see the new entities; restarting the app alone is not enough.
2. **Set up your grid connection.**<br>
   In V2G Liberty's settings, if *Grid connection* shows "Not fully set up", click *Fix this*.
   Enter the capacity per phase (the value of your main fuse, usually 25 A or 35 A) and
   choose your charger's phase. Until then, charging is not limited to your connection's capacity.
3. **Used the load balancer?**<br>
   Check the host name or IP address under *Charger*: it should now be the address of the charger
   itself. Then set up your grid connection (step 2). Until you do, there is no limit at all, not
   even the load balancer's.

# What's changed?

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
