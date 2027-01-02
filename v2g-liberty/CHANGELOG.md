# After updating

1. **On the contract *Other supplier* (previously *Generic*)? Check your purchase costs, VAT
   and feed-in payment.**<br>
   From 1 January the schedule uses them: with purchase costs of 0, taking power from the grid
   looks as cheap as feeding it in, and V2G Liberty charges and discharges the car at a loss.
   Under *Electricity contract* in V2G Liberty's settings, enter as *Purchase costs* your
   supplier's fee plus the energy tax per kWh, excluding VAT, then the VAT percentage. As
   *Feed-in payment*, enter what your supplier pays on top of the market price per kWh you feed
   in, or a negative amount if it withholds one (feed-in costs).
   With Zonneplan, or Frank Energie with Slim Terugleveren (ticked when you signed up), choose
   your supplier instead: it is now in the list. With Frank Energie without Slim Terugleveren,
   stay on *Other supplier* and enter Frank's fee as a negative feed-in payment.
2. **Restart Home Assistant once**<br>
   Only then does Home Assistant see the new entities; restarting the app alone is not enough.
3. **Set up your grid connection.**<br>
   In V2G Liberty's settings, if *Grid connection* shows "Not fully set up", click *Fix this*.
   Enter the capacity per phase (the value of your main fuse, usually 25 A or 35 A) and
   choose your charger's phase. Until then, charging is not limited to your connection's capacity.
4. **Have solar panels? Add them.**<br>
   Under *Solar panels* in V2G Liberty's settings. With your grid connection, they give the
   schedule forecasts of what your home uses and your panels produce. Without them, V2G Liberty
   plans on prices only.
5. **Used the load balancer?**<br>
   Check the host name or IP address under *Charger*: it should now be the address of the charger
   itself. Then set up your grid connection (step 3). Until you do, there is no limit at all, not
   even the load balancer's.
6. **Use the Wallbox app during Pause? Give it control first.**<br>
   V2G Liberty now keeps control of the Wallbox Quasar in Pause, so the Wallbox app is refused.
   In V2G Liberty's settings, under *Charger*, choose *Give control to the Wallbox app*.
7. **Ever changed the app's *Network* settings, or forwarded port 5050 in your router?
   Close the port.**<br>
   The port leads to AppDaemon, the software V2G Liberty runs on, and has no password: anyone who
   can reach it can control Home Assistant. V2G Liberty does not need it, and this update closes
   it, but a port you once saved under *Network* stays open. To close it: in Home Assistant, open
   the V2G Liberty app, go to *Configuration* → *Network*, choose *Reset to defaults* and restart
   the app. In your router, remove the rule for port 5050.
   Do you use the port yourself, for example for the `v2g_data` REST endpoint? Set it again under
   *Network*, or use the `v2g_data_query` event instead.

# What's changed?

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

## Complete changelog of all releases

To keep things readable here a separate document is maintained
with [the complete list of all changes for all past releases](changelog_of_all_releases.md).


&nbsp;
