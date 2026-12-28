# Checklist: running V2G Liberty against your own FlexMeasures instance

V2G Liberty is developed and tested against the FlexMeasures instance operated by
Seita (`https://ems.seita.energy`). You can point it at your own instance instead:
in V2G Liberty go to *Settings → Smart schedule*, switch on *Use other server*
and enter the URL and the credentials of your FlexMeasures user.

This checklist lists what your instance, your user account and your asset and
sensor structure must look like for that to work. Every item is marked:

- **Required** – without it V2G Liberty cannot connect or cannot schedule.
- **Optional** – only needed for the feature named in the heading.
- **Automatic** – V2G Liberty creates or adopts it itself, provided the account
  has the rights to do so. You only need to check it if you pre-create things or
  if something goes wrong.

---

## 1. The FlexMeasures server

- [ ] **Required** – The server is reachable from the machine that runs Home
      Assistant. Enter the URL as `https://host[:port]` or `http://host[:port]`.
      A URL without a scheme is treated as `https://`. Plain `http://` is
      allowed, for example on your LAN.
- [ ] **Required** – The server exposes FlexMeasures API version **v3_0**.
      V2G Liberty uses `flexmeasures-client` 0.9.6, which supports no other
      version.
- [ ] **Required** – The FlexMeasures version is recent enough for the
      scheduling request V2G Liberty sends. The current V2G Liberty release is
      verified against **FlexMeasures 1.1.0rc2** (Seita's instance, with the
      plugins `flexmeasures_entsoe` 0.10, `flexmeasures_weather` 0.1 and
      `seita_ems` 0.10.8). Older versions have not been tested. The request
      uses these fields:
  - flex-model: `power-capacity` (with unit), `soc-at-start`, `soc-unit`,
    `soc-min`, `soc-max`, `soc-minima` and `soc-maxima` as lists of time
    ranges, `roundtrip-efficiency`, `consumption-capacity` and
    `production-capacity` as lists of time ranges with unit `W`, and
    `state-of-charge` as a sensor reference.
  - flex-context: `consumption-price` and `production-price` as sensor
    references, `relax-soc-constraints`, `relax-capacity-constraints` and,
    once a grid connection is configured, `aggregate-consumption` and
    `aggregate-production` as sensor references. Whether the last two need
    the `seita_ems` plugin or are part of FlexMeasures itself is not known to
    us.
  - On FlexMeasures 0.33 and newer the client waits for the scheduling job
    through the jobs endpoint; older servers are polled instead.
- [ ] **Required** – Scheduling works: a Redis instance and at least one
      worker on the `scheduling` queue are running, and the `StorageScheduler`
      is available. A result from the `StorageFallbackScheduler` in which all
      values are equal is treated by V2G Liberty as "no schedule".
- [ ] **Required for grid and solar monitoring** – The generic asset types
      `building` and `solar` exist. The standard
      `flexmeasures add initial-structure` command creates them.
- [ ] **Recommended** – The developer endpoint
      `GET /api/dev/sensor/<id>/chart_data` is reachable with the user's token.
      V2G Liberty uses it once to find the data source id of its own charger
      measurements. If it is unavailable the app still works, but the
      historical import of charger power cannot filter out scheduler data.

## 2. The account and the user

- [ ] **Required** – A FlexMeasures user with an e-mail address and a password
      of at least 6 characters, in an account of its own. V2G Liberty logs in
      with these credentials and uses the resulting token for everything else.
- [ ] **Required** – The account contains at least one asset. The settings
      dialog lists the assets of the account and refuses to save when there
      are none.
- [ ] **Recommended** – Create an empty top-level asset named exactly
      `Mains Connection`, of type `building`, in the account up front (see
      section 5). V2G Liberty then finds it by name and only needs the right
      to create **child** assets and sensors; the user never needs the right
      to create a top-level asset.
- [ ] **Required** – The user may do all of the following within its own
      account:
  - read assets and sensors, including the sensors of other assets in the
    account;
  - create child assets and sensors (and a top-level asset, if you did not
    pre-create the Mains Connection);
  - update assets: `name`, `attributes`, `parent_asset_id` and
    `sensors_to_show`; update sensor `attributes`;
  - post sensor data;
  - trigger a schedule on the charger power sensor and read the result.
- [ ] **Required** – The user can **read** the price and emission sensors it
      optimises against (section 4). On Seita's instance those sensors are not
      public and access is arranged on the server side, so do not copy that
      set-up blindly. On your own instance the straightforward options are to
      put them on an asset in the user's own account, or on a public asset
      (an asset without an owning account). Test it with the user's token:
      `GET /api/v3_0/sensors/data` for the price sensor must return data.
- [ ] **Recommended** – Use a dedicated, **non-admin** user per V2G Liberty
      installation. V2G Liberty looks assets up by name and expects exactly one
      non-scheduler data source on the charger power sensor; an admin user that
      sees other accounts' assets, or two installations sharing one user, can
      make those lookups ambiguous.

## 3. The charger asset (Required)

V2G Liberty controls one charger. It finds the charger asset by the **exact
name** you select in the settings dialog, among the assets of the account.

- [ ] **Required** – One asset for the charger, with a name that is unique
      within the account. V2G Liberty does not check the asset type, so any
      type works; `two-way_evse` from the standard initial structure describes
      a bidirectional charger best.
- [ ] **Recommended** – Latitude and longitude are set. V2G Liberty copies
      them to the assets it creates itself; without them it uses 52.0 / 4.0.
- [ ] **Required** – The asset has the sensors below. V2G Liberty finds them
      by a **case-insensitive substring match on the sensor name**, so
      `Nissan Leaf Power` and `power` both match "power". When more than one
      sensor matches, the last one listed wins, so make sure exactly one does.

| Purpose | Name must contain | Unit | Event resolution | Written by |
|---|---|---|---|---|
| Charger power | `power` (and **not** `aggregate`) | **MW** | **PT5M** | V2G Liberty (measurements) and the FlexMeasures scheduler |
| State of charge | `state of charge` | `%` | PT5M | V2G Liberty |
| Availability | `availability` | `%` | PT5M | V2G Liberty |
| Charging cost | `charging cost` | any | any | nobody (legacy: found but never written or read; may be left out) |

Notes on the power sensor:

- The schedule is requested **on this sensor**. Its event resolution becomes
  the resolution of the schedule, and V2G Liberty rejects any schedule finer
  than 5 minutes. Keep it at PT5M.
- V2G Liberty reads the schedule values **as megawatts** and multiplies by
  1,000,000 to get watts for the charger. A power sensor in kW or W would make
  the charger receive a thousand (or a million) times too little power. The
  unit must be `MW`.
- Measurements are posted in MW as 5-minute averages, every five minutes, in
  batches of up to 288 values (24 hours), and may contain `null` for intervals
  without data.
- The timezone of all sensors should be the timezone of your Home Assistant
  installation. Sensors V2G Liberty creates itself get that timezone.

If your electricity contract is **Amber Electric (AU)** or **Octopus Energy
(GB)**, the charger asset also carries the price sensors; see section 4B.

## 4. Price and emission sensors (Required for scheduling)

V2G Liberty optimises against a consumption price sensor and a production
price sensor (or, in emissions mode, against an emission intensity sensor).
Which sensors it uses depends on the electricity contract chosen in
*Settings → Electricity contract*.

### 4A. EPEX day-ahead contracts (Netherlands, Norway, and any other EPEX region)

> **Known limitation.** For these contracts V2G Liberty currently uses
> **fixed sensor ids that exist on Seita's instance** (for example sensor 14
> for the EPEX NL day-ahead price and 27 for the emission intensity, with
> other ids per Dutch supplier). It also checks whether tomorrow's prices have
> been published by reading sensor **14** with data source **37**. On your own
> instance those ids will point to other sensors, or to nothing, and there is
> no setting yet to change them. **A setting for these sensor ids is planned.**
> Until it ships, EPEX-based contracts do not work on your own instance.
> On Seita's instance these sensors are filled by the `flexmeasures_entsoe`
> plugin.

Once the setting exists, this is what those sensors must provide:

- [ ] **Required** – A consumption price sensor and a production price sensor
      (they may be the same sensor) with a unit convertible to `cEUR/kWh`,
      for example `EUR/MWh`. V2G Liberty requests the data in `cEUR/kWh` at a
      15-minute resolution and lets FlexMeasures convert and resample.
- [ ] **Required** – The prices run from yesterday 00:00 up to and including
      the end of tomorrow, as soon as the day-ahead market publishes them
      (around 13:00 CET). V2G Liberty checks for tomorrow's data from about
      13:35 local time onwards and retries every two hours until late the next
      morning.
- [ ] **Required for the "nl_generic" contract** – The sensor holds the **raw
      market price**, without VAT and without the supplier's markup. V2G
      Liberty adds the VAT percentage and markup the user enters. For the
      named Dutch suppliers and for other regions the sensor must hold the
      **all-in consumer price**, because nothing is added.
- [ ] **Required for emissions optimisation** – An emission intensity sensor
      with a unit convertible to `kg/MWh`. V2G Liberty requests it at a
      5-minute resolution.
- [ ] **Required for the historical import** – Prices before 1 October 2025
      are read at a 60-minute resolution, later ones at 15 minutes.

### 4B. Amber Electric (AU) and Octopus Energy (GB)

For these contracts V2G Liberty fetches the prices from the supplier's API
itself and **posts** them to FlexMeasures, so the sensors must exist
beforehand but no external price feed is needed. This path has no fixed
sensor ids and works on your own instance today.

- [ ] **Required** – Three extra sensors **on the charger asset**, found by
      case-insensitive substring match on the name:

| Purpose | Name must contain | Unit (Amber) | Unit (Octopus) | Event resolution |
|---|---|---|---|---|
| Consumption price | `consumption` (e.g. `Consumption price`) | `AUD/MWh` | `GBP/MWh` | PT30M |
| Production price | `production` (e.g. `Production price`) | `AUD/MWh` | `GBP/MWh` | PT30M |
| Emission intensity | `intensity` (e.g. `CO₂ intensity`) | `%` (share of renewables) | `kg/MWh` | PT30M |

- [ ] **Required** – The power, state of charge and availability sensor names
      do **not** contain `consumption`, `production` or `intensity`, or they
      would be mistaken for price sensors.

## 5. The Mains Connection asset (Optional – grid connection monitoring)

When the user saves the *Grid connection* settings, V2G Liberty builds this
structure. Everything here is **Automatic**; the checklist items are what
must be true for that to succeed, and what to verify if you pre-create any
of it.

- [ ] **Recommended** – A **top-level** asset of type `building` named exactly
      `Mains Connection` already exists in the account, created by you (see
      section 2). V2G Liberty finds it by exact name and updates its
      attributes. If it does not exist, V2G Liberty creates it, which requires
      the right to create a top-level asset. There must be only one asset with
      this name.
- [ ] V2G Liberty writes these attributes on it: `phases` (1 or 3),
      `capacity_per_phase` (A), `v2g-liberty-version` and
      `home-assistant-version`. Attribute updates are merged, existing keys are
      kept.
- [ ] The **charger asset is re-parented** under the Mains Connection
      (`parent_asset_id`). The user must be allowed to do that.
- [ ] These sensors are created on the Mains Connection, all with event
      resolution **PT5M** and the Home Assistant timezone. If you pre-create
      them, the **names and units must match exactly**: V2G Liberty adopts an
      existing sensor by name without checking its unit, and every post to a
      sensor with the wrong unit is then rejected.

| Sensor name | Unit | Attributes | Written by | Notes |
|---|---|---|---|---|
| `Grid Consumption L1` … `L3` | `kW` | `consumption_is_positive: true` | V2G Liberty | one per phase |
| `Grid Production L1` … `L3` | `kW` | | V2G Liberty | one per phase |
| `Residential Load L1` … `L3` | `kW` | `consumption_is_positive: true` | V2G Liberty | grid minus solar minus car, per phase |
| `Aggregate Power` | `kW` | | FlexMeasures scheduler | V2G Liberty never posts to it |
| `Aggregate Consumption` | `kW` | `consumption_is_positive: true` | V2G Liberty (kWh increments) and FlexMeasures | referenced as `aggregate-consumption` in the flex-context |
| `Aggregate Production` | `kW` | | V2G Liberty (kWh increments) and FlexMeasures | referenced as `aggregate-production` in the flex-context |
| `EMS Status` | `dimensionless` | | V2G Liberty | integer code of the app state |

- [ ] The user may set `sensors_to_show` on the asset; V2G Liberty lists all
      of the above there.
- [ ] Aggregate Consumption and Aggregate Production are posted as **kWh per
      5-minute interval** to a sensor defined in kW. FlexMeasures must accept
      that conversion.

## 6. Solar panel assets (Optional – solar monitoring)

Saving a solar panel in *Settings → Solar panels* requires the Mains
Connection to exist first (section 5). Everything here is **Automatic**.

- [ ] Per panel one asset of type `solar`, child of the Mains Connection,
      named as the user named the panel in the dialog. After the first save
      the asset is tracked by id, so a later rename updates it in place.
- [ ] Attributes: `peak_power_wp`, `connected_to_phase` (a list such as `[2]`
      or `[1, 2, 3]`, or `null` on a single-phase connection) and
      `v2g_liberty_deleted_at` (an ISO timestamp once the panel is removed in
      V2G Liberty, `null` while active).
- [ ] One sensor named `Power`, unit `kW`, event resolution PT5M, listed in
      `sensors_to_show`. The same warning as in section 5 applies to a
      pre-created sensor with another unit.

## 7. What V2G Liberty writes to FlexMeasures (summary)

All measurement posts are 5-minute averages, sent every five minutes (about 20 s
after the interval closes) in blocks of at most 288 values, and may contain
`null`.

| Target sensor | Posted unit | Notes |
|---|---|---|
| Charger power | `MW` | |
| Charger state of charge | `%` | |
| Charger availability | `%` | |
| EMS Status | `dimensionless` | only once the grid connection is configured |
| Grid Consumption / Production / Residential Load L*n* | `kW` | |
| Aggregate Consumption / Production | `kWh` per interval | only when meter registers are configured |
| Solar panel `Power` | `kW` | |
| Amber / Octopus prices and intensity | see section 4B | 30-minute values |

Asset attributes written: see sections 5 and 6, plus `connected_to_phase` on
the charger asset (a list of phases, or `null`).

Expect at most about 15 data posts per five minutes for a 3-phase grid with two
panels (about 180 per hour, far below FlexMeasures' default rate limit),
plus a schedule trigger whenever the state of charge, the calendar or the
settings change.

## 8. Verifying the set-up

1. In *Settings → Smart schedule*, switch on *Use other server*, enter the
   URL, e-mail and password and press *Continue*. You should see
   **Login successful** and a list of the account's assets. Select the charger
   asset and save.
2. After saving, the card shows *Connected, last contact … ago*.
3. In the V2G Liberty log (the add-on log, or `appdaemon_main.log`) look for:
   - `FM sensors:` followed by non-zero ids for `POWER`, `AVAILABILITY` and
     `SOC`. A `0` means the sensor was not found by name.
   - `FM_OPTIMISATION_CONTEXT=` listing the price sensors in use.
   - `flex_model:` followed by a schedule arriving a little later; the
     dashboard then shows the schedule line in the chart.
   - After saving the grid connection: `Grid FM provisioning complete`.
   - After saving a panel: `Solar panel FM provisioning complete`.
4. In FlexMeasures, open the charger power sensor: you should see 5-minute
   measurements arriving on the hour, and scheduler values ahead of now.
5. If you **change the server URL** on an installation that was already
   configured, restart the V2G Liberty add-on afterwards so every module uses
   the new server.
