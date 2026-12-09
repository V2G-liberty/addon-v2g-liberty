# What's changed?

## 0.9.1 (unreleased)

### Added

- 🚀 FEAT: Built-in load balancing per phase, also for 3-phase connections (#524, #553, #555, #556)
- 🚀 FEAT: Prepared for reaction rules in schedules: computed, not yet acted on (#529, #530)
- 🚀 FEAT: Measurements go to FlexMeasures every five minutes instead of hourly (#528)
- 🚀 FEAT: A sensor shows how long the charger takes to follow a new setpoint (#532)

### Fixed

- 🪲 BUG: A grid or solar sensor that appeared after start-up was read as kW (#524)
- 🪲 BUG: A setpoint that failed to reach the charger was not sent again (#554)
- 🪲 BUG: After a restart the settings cards sometimes still could not reach V2G Liberty (#557)

### Removed

- 🛠️ The Modbus-proxy load balancer; its users: check charger host and grid connection (#525, #541)

### Changed

- 🛠️ Cards show the grid connection's power limit, not load balancer advice (#527)
- 🛠️ Reaction rules tuned in tests (#533, #534, #536, #538, #539, #540, #543, #544, #546, #547)
- ⬆️ Bump flexmeasures-client to 0.10.0 (#552)

## Complete changelog of all releases

To keep things readable here a separate document is maintained
with [the complete list of all changes for all past releases](changelog_of_all_releases.md).


&nbsp;
