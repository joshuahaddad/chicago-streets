# Bike-lane data

This page says what public data could time Chicago's bike-lane installations and match them to crashes. The planned study is a staggered-rollout difference-in-differences (DiD): crashes on a segment before and after it gets a lane, against segments not yet treated, split by lane type. Counts are as of 2026-11-28.

## Summary

The Chicago Data Portal's bike-route datasets have a lane type but no installation date. The Chicago Department of Transportation (CDOT) publishes the same network as public ArcGIS layers, and those do carry dates. The December 2025 layer has an install year on all but one of its 1,008 segments, and a year and month on 941 (93%). No source gives a day.

CDOT's recorded date is not always the first installation. On 662 segments dated 2015 or later, 524 (79%) agree with the portal's archived snapshots of the network. Most of the rest are protected lanes whose recorded year is a later rebuild. Diffing the snapshots gives an independent first-appearance bracket 4 to 31 months wide, and a treatment date should combine the two.

Citywide crash reporting starts in September 2017. From then to 2026-11-28 there are 18,421 located crashes involving a cyclist, and about half lie within 15 m of a bikeway. Divvy trips give exposure at a station or 0.01° grid cell, not per segment.

**Recommendation (for the owner to confirm): go**, with month-level timing for 2018–2025 installations, protected, painted and greenway lanes as the main contrasts, and buffered and shared lanes pooled or dropped. [Go/no-go](#gono-go) gives the reasoning and the fallback.

## Lane types

The sources name the same types differently. This page uses five classes:

| Class | Data Portal and ArcGIS labels |
|---|---|
| protected | `CYCLE TRACK` (to 2018), `PROTECTED BIKE LANE`, `PROTECTED`, `Protected Bike Lane` |
| buffered | `BUFFERED BIKE LANE`, `BUFFERED`, `Buffered Bike Lane` |
| painted | `BIKE LANE`, `BIKE`, `Bike Lane` |
| shared | `SHARED-LANE`, `SHARED LANE`, `SHARED`, `Marked Shared Lane` |
| greenway | `NEIGHBORHOOD GREENWAY`, `NEIGHBORHOOD`, `Neighborhood Greenway` |

A neighborhood greenway is a traffic-calmed side street with shared-lane markings. The issue's four types (protected, buffered, painted, shared) leave it out. Trails, access paths and recommended routes appear in the older vintages only, and the counts below leave them out.

## Data Portal bike routes

[Bike Routes](https://data.cityofchicago.org/d/hvv9-38ut) (`hvv9-38ut`) is the current network: 1,008 segments, 445.6 miles of centreline, last updated 2025-12-16. Its type field is `displayrou`. It has no date field. Its other fields are street, from and to street, one-way direction and a contraflow flag.

The portal keeps nine older vintages as "Deprecated" datasets. None has a date field. Each was created when the main dataset was replaced, so it holds the network as published from the previous replacement until that date. Two checks confirm this. `9saw-v2cz` ("Deprecated December 2022", 883 rows) is identical in rows and types to the Internet Archive's copy of `hvv9-38ut` taken in November 2022, whose `rowsUpdatedAt` is 2022-01-28. And the [Big Ten Academic Alliance geoportal](https://geo.btaa.org/catalog/s72g-kd5k) lists `s72g-kd5k` ("Deprecated November 2018") under its source file name, `CDOT_Bikeways_2016_0311`. A vintage's name is the month it was replaced, and its content can be years older.

| Dataset | Name | Published | Rows | Type field |
|---|---|---|---|---|
| [`qbbe-eqz7`](https://data.cityofchicago.org/d/qbbe-eqz7) | Deprecated December 2014 | to 2014-12-18 | 957 | `bikeroute`, coded `type` |
| [`d6m3-6qzf`](https://data.cityofchicago.org/d/d6m3-6qzf) and [`s5am-iwmv`](https://data.cityofchicago.org/d/s5am-iwmv) | Deprecated March 2016, parts 1 and 2 | 2014-12-19 to 2016-05-06 | 1,050 + 11 | `bikeroute` |
| [`s72g-kd5k`](https://data.cityofchicago.org/d/s72g-kd5k) | Deprecated November 2018 | 2016-05-06 to 2018-11-30 | 568 | `bikeroute`, `status` |
| [`auur-f9g5`](https://data.cityofchicago.org/d/auur-f9g5) | Deprecated February 2020 | 2018-11-30 to 2020-02-11 | 726 | `bikeroute` |
| [`ard8-rcb7`](https://data.cityofchicago.org/d/ard8-rcb7) | Deprecated January 2021 | 2020-02-11 to 2021-04-16 | 774 | `displayrou` |
| [`8ec2-eaj2`](https://data.cityofchicago.org/d/8ec2-eaj2) | Deprecated November 2021 | 2021-04-16 to 2022-01-28 | 897 | `displayrou` |
| [`9saw-v2cz`](https://data.cityofchicago.org/d/9saw-v2cz) | Deprecated December 2022 | 2022-01-28 to 2023-01-18 | 883 | `displayrou` |

The [Internet Archive](https://web.archive.org/web/*/data.cityofchicago.org/api/views/hvv9-38ut/rows.json*) holds three more versions of `hvv9-38ut` from after 2023-01-18. They were published on 2023-01-18 (953 rows), 2024-10-04 (841 rows) and 2025-01-31 (931 rows), so the 2023–2025 gap splits into three intervals. The archive's 2021-02-28 copy is truncated and unreadable.

Every vintage downloads in full with `https://data.cityofchicago.org/resource/<id>.geojson?$limit=50000`. Each archived copy is at `https://web.archive.org/web/<timestamp>id_/https://data.cityofchicago.org/api/views/hvv9-38ut/rows.json?accessType=DOWNLOAD`, with timestamps `20230810230739`, `20241210120947` and `20250131232308`.

### Dating by diffing vintages

A segment's installation can be bracketed by the first vintage that has a lane of the same class within 20 m of it. The lane went in before that vintage was published and after the previous one was. Sampling the current network every 25 m gives these miles by the interval in which each class first appears:

| Class | Current miles | Before 2012-12 | 2012-12 to 2016-05 | 2016-05 to 2020-02 | 2020-02 to 2022-01 | 2022-01 to 2025-01 | 2025-01 to 2025-12 |
|---|---|---|---|---|---|---|---|
| protected | 68.5 | 3.7 | 16.9 | 4.1 | 11.0 | 21.5 | 11.3 |
| buffered | 106.1 | 1.5 | 69.1 | 19.7 | 8.5 | 6.3 | 1.0 |
| painted | 138.1 | 60.9 | 4.1 | 11.0 | 30.0 | 29.9 | 2.3 |
| shared | 46.8 | 22.1 | 4.5 | 5.2 | 12.6 | 1.7 | 0.7 |
| greenway | 85.0 | 0 | 1.5 | 13.0 | 12.6 | 45.0 | 12.8 |

The first column assumes `qbbe-eqz7` was published in December 2012, when the portal's first bike-route map ([`3w5d-sru8`](https://data.cityofchicago.org/d/3w5d-sru8)) was created. Its true start is unrecorded. The table merges the snapshot intervals for width. The finest interval is the gap between successive publications: 24, 17, 31, 15, 14 and 9 months to January 2022, then 12, 21, 4 and 11 months. An upgrade, such as painted to protected, shows as the new class's first appearance. A downgrade or a re-drawn centreline can show as a spurious appearance, which the 20 m tolerance mostly absorbs.

## CDOT ArcGIS layers

CDOT's [Existing Bike Network](https://www.chicago.gov/bikemap) page embeds an ArcGIS web map, [`a693899119c34a71a1e9120802633e6a`](https://www.arcgis.com/home/item.html?id=a693899119c34a71a1e9120802633e6a). Its layers, and others in the same organisation, are public feature services under `https://services7.arcgis.com/A03QrhyHnDaUmK0W/arcgis/rest/services/`. They answer anonymous queries. Unlike the portal, they keep CDOT's working fields, including install year and month.

| Service | Rows | Date fields | Segments with year | With year and month |
|---|---|---|---|---|
| `Dec2025_Bike_Network_Internal_Basemap` | 1,008 | `BW_INST_YR`, `BW_INST_MO`, `PBL_CON_YR` | 1,007 | 941 |
| `BikeNetwork_2025_09_26_web` | 963 | `BW_INST_YR` | 962 | none |
| `BikewayNetwork2025_2015_06_05_fordisplay` | 933 | `BW_INST_YR`, `BW_INST_MO`, `PBL_CON_YR`, `BW_AGE` | 932 | 865 |
| `Chicago_Bike_Facilities_2023` | 953 | `INST_YR`, `INST_MO`, `INST_TYPE`, `MAIN_YR`, `MAIN_MO` | 947 | 900 |
| `Bikeways_2020`, layer 1 (December 2020) | 897 | as 2023 | 811 | 771 |
| `Bikeways_2015` | 560 | `Yr_Install` | 154 (2014–2015 only) | none |
| `Bikeways_2010` | 358 | `Yr_Install` | 21 (2010–2011 only) | none |

`Dec2025_Bike_Network_Internal_Basemap` matches the portal's current dataset: 1,008 rows and 445.5 miles. Its install years run from 1995 to 2025. 181 segments have a `PBL_CON_YR`. Despite its name, it holds the year a segment first became protected (on 157 of 173 protected segments), not the year it got concrete curbs, so it doesn't identify upgrades or hardening. Months cluster in the construction season, May to December. Month `0` means unknown, and one segment has `9999`. The 2023 and 2020 layers record `INST_TYPE` (`NEW`, `UPGRADE`, `MAINTAIN`) and the project name (`INST_PRO`).

Segments and miles in the December 2025 layer by recorded install year:

| Class | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 |
|---|---|---|---|---|---|---|---|---|
| protected | 7 / 2.2 | 4 / 1.7 | 2 / 0.4 | 7 / 2.4 | 10 / 3.8 | 56 / 27.0 | 47 / 15.0 | 24 / 12.4 |
| buffered | 17 / 10.5 | 17 / 5.2 | 4 / 3.1 | 9 / 3.8 | 6 / 3.1 | 2 / 0.1 | 7 / 2.4 | 2 / 0.8 |
| painted | 7 / 3.7 | 13 / 3.9 | 29 / 14.2 | 22 / 16.3 | 19 / 13.7 | 11 / 5.5 | 26 / 12.2 | 8 / 2.6 |
| shared | 8 / 2.3 | 4 / 1.4 | 14 / 5.8 | 7 / 6.3 | 4 / 1.0 | 1 / 0.1 | 4 / 0.7 | 1 / 0.6 |
| greenway | 21 / 7.7 | 13 / 3.0 | 6 / 3.0 | 25 / 9.2 | 36 / 12.3 | 47 / 17.5 | 41 / 15.2 | 55 / 13.6 |

Rerun any layer's counts with `<service>/FeatureServer/0/query?where=1%3D1&outFields=*&outSR=4326&f=geojson`. Page it with `resultOffset`, 1,000 rows at a time.

### How far the recorded dates can be trusted

The test compares each segment's recorded year and month against the portal vintages. A segment agrees when its date falls between the publication of the last vintage without it and the first vintage with it, with 60 days' slack. Of the 662 segments dated 2015 or later with a month:

- 524 (79%) agree. The median gap from the recorded date to the first vintage that shows it is 5.5 months, and the 90th percentile is 13.7 months.
- 97 have a recorded date after the vintages already show them. Most are protected lanes rebuilt after first installation. Examples are Jackson Blvd from Hamlin to Central Park (concrete in 2012, recorded 2025), Desplaines St and Douglas Blvd. The December 2025 layer keeps only the latest work on a segment.
- 41 have a recorded date before the last vintage that lacks them. Most are 2018 greenways first published in 2020, which is a publication lag or a planned date.

The earlier layers keep the earlier dates. A first-installation date per segment can take the earliest recorded date across the 2020, 2023 and 2025 layers, checked against the vintage bracket. This page has not tested that rule.

These layers are not an open-data release. They have no licence statement and no promise to stay up, and one is named "Internal". A study should save its own copy of every layer it uses.

## CDOT reports and press

CDOT's [2023 Cycling Year in Review](https://www.chicago.gov/city/en/sites/complete-streets-chicago/home/featured-projects-and-innovations/2023-year-in-review.html) gives citywide totals: 50 miles of bikeways, including 27 miles of new and upgraded protected lanes and 18 miles of greenways. The [2024 highlights](https://www.chicago.gov/city/en/sites/complete-streets-chicago/home/featured-projects-and-innovations/CompleteStreets2024Highlights.html) give over 15 miles of protected lanes and nearly 16 miles of greenways for 2024. The year in review links a [2023 Chicago Cycling Update](https://www.chicago.gov/content/dam/city/depts/cdot/bike/2023/2023_Chicago%20Cycling%20Update.pdf), which this page did not read. CDOT's [project pages](https://www.chicago.gov/city/en/sites/complete-streets-chicago/home/featured-projects-and-innovations/projects0.html) give a season, such as [Jackson Boulevard](https://www.chicago.gov/city/en/sites/complete-streets-chicago/home/featured-projects-and-innovations/projects0/JacksonBoulevard.html) completed in fall 2023. [Streetsblog Chicago](https://chi.streetsblog.org/2023/11/01/cdot-complete-streets-director-david-smith-2023-was-chicagos-busiest-bikeway-installation-year-ever) and [Block Club](https://blockclubchicago.org/2024/01/11/city-installed-50-miles-of-bike-friendly-stretches-in-2023-and-has-more-planned-for-2024/) report installations as they happen, and sometimes give a day.

None of these lists every segment. They serve to check the dates of a few large projects. chicago.gov refuses automated requests, so this page read its CDOT pages through the Internet Archive.

## Crashes

[Traffic Crashes – Crashes](https://data.cityofchicago.org/d/85ca-t3if) (`85ca-t3if`) holds 1,117,461 crashes from 2013-03-03 to 2026-11-28. Its description says that police electronic reporting covers some districts in 2015 and is citywide only from September 2017. Monthly counts agree: about 4,000–7,700 a month from January to August 2017, then 9,000–10,100 from September. A panel should start in September 2017, or at January 2018 for whole years.

Each crash has `latitude` and `longitude`, missing on about 1% (1,174 of 101,615 in 2026) and zero on 75. Each also has `street_no`, `street_direction` and `street_name`, which together give an address. Each has `intersection_related_i` and `dooring_i`.

Two tables join to crashes on `crash_record_id`. [People](https://data.cityofchicago.org/d/u6pd-qa9d) (`u6pd-qa9d`) has `person_type = 'BICYCLE'` for 20,036 cyclists in 19,843 crashes. Its `injury_classification` covers fatal and incapacitating injuries, and `pedpedal_location` says whether the cyclist was in a bike lane or bikeway. [Vehicles](https://data.cityofchicago.org/d/68nd-jvt3) (`68nd-jvt3`) has `unit_type = 'BICYCLE'` on the same 20,036 units. On crashes, `first_crash_type = 'PEDALCYCLIST'` marks 19,503 crashes, all of which have a cyclist in People.

Cyclist crashes per year, from `SELECT date_extract_y(crash_date) AS y, count(distinct crash_record_id) WHERE person_type='BICYCLE' GROUP BY y` on `u6pd-qa9d`:

| 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 to 11-28 |
|---|---|---|---|---|---|---|---|---|
| 1,948 | 1,911 | 1,390 | 1,561 | 1,717 | 1,973 | 2,339 | 2,521 | 2,703 |

### Matching a crash to a segment

A crash can match a segment in two ways. A spatial buffer matches a crash's coordinates to the nearest segment within a distance. A name-and-address match pairs `street_name` and `street_no` with a segment's street and address range. The current ArcGIS layer has street, from and to street, but its address-range fields (`ST_L_F_ADD` and the others) appear only in the 2024 and June 2025 layers.

A buffer test on the PEDALCYCLIST crashes from September 2017 with coordinates matched 9,477 of 18,421 (51%) within 15 m of a December 2025 segment, and 9,865 (54%) within 30 m. By the nearest segment's class at 15 m: painted 3,861, buffered 2,127, protected 1,976, shared 770 and greenway 743. Segments that are protected now carried 200 to 330 cyclist crashes a year from 2018 on.

A crash at an intersection lies within the buffer of both streets. The study needs a rule for those: the nearest segment, the street named in `street_name`, or leaving intersection crashes out. Police place crash coordinates from the report, so a block-level error of tens of metres is common.

## Exposure

**Divvy.** The portal's [Divvy Trips](https://data.cityofchicago.org/d/fg6s-gzvg) (`fg6s-gzvg`) holds 21,242,740 trips from 2013-06-27 to 2019-12-31, station to station, with station coordinates. Divvy's [public bucket](https://divvy-tripdata.s3.amazonaws.com/index.html) holds quarterly files from 2013 to 2020 Q1 and monthly files from April 2020 to October 2026. Monthly files have `rideable_type` (classic or electric), start and end station, and `start_lat`, `start_lng`, `end_lat`, `end_lng`. In February 2026, 32,069 of 201,450 trips (16%) had no start station. Those trips are dockless e-bike trips, and their coordinates are rounded to 0.01° (about 1 km). Station trips have full-precision station coordinates. No trip has a route, so exposure on a segment needs a routing model, or the study must use trips starting or ending near the segment.

**CDOT counters.** CDOT's ArcGIS organisation has `monthly_bike_counts_5_10_24v2`, monthly 2023 bike counts at 88 camera-counted intersections installed 2020–2022. It also has `2023_Miovision_Bike_Summary`, 2023 averages at 359 intersections installed 2020–2024. Neither covers years before its counter went in, so neither gives pre-installation exposure for a 2018–2022 lane.

**Strava Metro.** Strava gives aggregated, segment-level ride counts to planning agencies and researchers who apply. It is not public data, and this page did not apply.

**Census.** The American Community Survey (ACS) table B08301 gives the share of workers who commute by bicycle, by census tract, as five-year estimates each year from 2009. It is too coarse in space and time to measure exposure on a segment, but it can serve as an area-level control.

## Go/no-go

**Recommendation, for the owner to decide: go.**

The design needs a treatment date per segment, a type per segment, crashes per segment over time, and enough treated segments per type with pre- and post-periods. The data supports the first three. Month-level dates exist for 93% of segments, and the vintage diff checks them. Types exist in every source. Crashes have coordinates and full coverage from September 2017.

The fourth holds for some types only. From 2018 to 2025, by recorded date, CDOT installed about 65 miles of protected lane, 72 miles of painted lane and 82 miles of greenway. By first appearance in the vintages, protected lanes new since November 2018 come to about 45 miles. Buffered lanes after 2019 come to about 13 miles and shared lanes to about 15, so a separate buffered or shared estimate would be noisy. Cyclist crashes run about 3 to 5 per protected-lane mile a year, which is thin per segment but workable pooled across a cohort.

The risks are measurable, not fatal. Recorded dates can mark a rebuild, not the first install. Divvy gives no route, and a lane may draw riders, so a raw crash count can rise when risk per rider falls. Lanes are not placed at random either: CDOT targets streets by crash history, which a staggered design with not-yet-treated controls handles better than a naive before/after.

**Recount in the usable window.** The owner's cleaning rules ([Owner's answers](#owners-answers)) leave installations from September 2019 to November 2024. Each change of class on a December 2025 segment is a treatment, matched across the CDOT layers and the portal vintages, and dated by the earliest CDOT record of that class:

| Treatment | Segments | Miles |
|---|---|---|
| New protected | 33 | 11.2 |
| Painted or buffered to protected | 45 | 17.2 |
| Any class to protected | 81 | 29.2 |
| New painted or buffered | 115 | 63.1 |
| New greenway | 141 | 52.5 |
| New shared | 31 | 14.2 |
| Shared to painted or buffered | 15 | 10.2 |

At the crash rates above, protected lanes support one pooled estimate, about 90 to 150 cyclist crashes a year. Splitting new protected lanes from upgrades leaves each detecting only a change of about 35 to 45%. Painted or buffered lanes and greenways support estimates of their own; shared lanes and the small upgrade paths don't. Windows ending August 2025 or starting September 2018 change these counts by a few miles and not the conclusion. The comparison pool for upgrades is 270 painted or buffered segments (141 miles) that held that class through the whole crash period. A further 54 protected segments (24.8 miles) changed from posts to concrete curbs inside the window, 17 of them inside their own post-period; they aren't treatments ([Owner's answers](#owners-answers)).

**Fallback if no-go.** Use year-level timing from the vintage diff alone, with the portal's archived snapshots. Or restrict to the 2023–2025 protected-lane cohort (127 segments by recorded date), whose dates the vintages and press confirm most tightly. Or, at the narrowest, run before/after studies with matched comparison streets on a few large projects with known completion seasons, such as Jackson Blvd (2023), Kedzie Ave (2023) and Milwaukee Ave from California to Logan (2024).

## Owner's answers

1. **Treatment.** An upgrade (painted to protected, say) is a second treatment on the same segment. A segment's treatment date is the earliest date recorded for it across the CDOT layers. The CDOT ArcGIS layers are an acceptable source; the study keeps its own copies.
2. **Lane classes.** Shared (markings and signs only, no separation), suggested protection (painted and buffered), protected, and greenway (item 9). Shared lanes and the small upgrade paths are too few in the usable window for estimates of their own ([Go/no-go](#gono-go)). A shared lane is a light treatment, not an untreated street: the comparison group is streets with no bikeway of any type.
3. **Outcomes.** All injuries. The main analysis takes every crash with a cyclist in it ("are cyclists safer?"), including a motor vehicle hitting a cyclist; a crash record holds every unit in it, so a chain crash that began with a cyclist counts here too. Crashes with no cyclist ("does a lane change crashes between motor vehicles?") are a separate analysis, deferred. The two groups share no crash.
4. **Risk and totals.** A lane can draw riders, so a rise in cyclist crashes on a segment can be a fall in risk per trip. The study reports both risk per trip on the segment and total cyclist injuries across nearby streets, since some new riders move over from parallel streets, and states how each is calculated.
5. **Comparison segments.** The CDOT layers hold only streets that have a bikeway, so comparison segments are cut from the city's street centerlines. Each treated segment is matched to comparison segments on its properties before treatment, so that the comparison is a street that was a candidate for a lane but didn't get one. Riders who move to a new lane leave nearby streets, whose crashes then fall: that spillover lowers the counterfactual and hides the lane's benefit. Comparisons therefore come from outside a buffer ring around each treated segment, but from the same area, so they share its trends in population, construction and other unmeasured conditions. The ring is analysed as a group of its own, which measures the diversion. A cross street that meets a treated segment is inside its ring, so no intersection is shared by a treated segment and its comparison: a crash the lane causes there would otherwise land in both and pass for a comparison trend.
6. **The assumption.** The estimate rests on parallel trends: without the lane, the treated segment would have changed as its comparison did. A steady difference in crash levels cancels out. Parallel trends in counts and in proportions are different assumptions and give different estimates; which holds depends on whether crashes scale with exposure. A rate makes exposure explicit and a proportional model of counts assumes it, so the choice turns on whether exposure can be measured.
7. **Regression to the mean.** CDOT can pick a street after a chance spike in crashes, which then falls back with no lane and inflates the estimate. Matching uses several years before treatment, not the last year or a fitted slope (a spike in the last year steepens the slope), and leaves out a window just before installation. A window just after installation is left out too, for construction and adjustment.
8. **Usable cohorts.** Crashes are citywide from September 2017. With one year left out before installation and one clean year before that, the earliest usable installation is September 2019. With one year left out after installation and one clean year after, the latest is November 2024. The go recommendation holds only if the installed miles per class in that window still support a separate estimate.
9. **What is estimated.** Each class is estimated as built, the whole package: a greenway's diverters remove cars, a protected lane separates them, and both sit on one scale of separating cyclists from cars. The mechanism isn't separated out. Greenways are a class of their own, compared with matched residential streets with no bikeway; the cars they divert reach nearby arterials, whose crashes the ring measures.
10. **Upgrades.** A new lane is estimated against streets with no bikeway; an upgrade (painted or buffered to protected) is estimated separately, as the increment, against painted or buffered segments not yet upgraded. The upgrade holds the street fixed, so it compares lane types more cleanly than the new-lane estimates, which come from different kinds of street. CDOT upgrades its worst painted streets, so upgrades are matched on several years of history and the window before the upgrade is left out, as for new lanes.
11. **Intersections.** Crashes at a segment's intersections count in its outcome, reported apart from mid-block crashes and in the total. Leaving them out would hide crashes a lane moves from mid-block to its intersections, and overstate its benefit.
12. **Hardening.** A change from posts to concrete curbs on a protected lane isn't a treatment, because too few segments have one to estimate it. The protected estimate is for protected lanes as built, whatever mix of posts and concrete each segment had over its post-period.

## Open questions

1. **Exclusion windows.** Set from an event study by quarter: the quarters before installation where the gap between treated and comparison segments departs from zero, and the quarters after until it settles. The rule is fixed before the estimate is seen, placebo installation dates on comparison segments test it, and the estimate is reported under other windows too. CDOT's construction seasons and its stated selection rules are evidence on the window lengths.
2. **Upgrades as second treatments.** Standard staggered difference-in-differences estimators assume a segment stays treated once treated; how a second treatment is estimated is open.
3. **The buffer ring.** Its width, and what counts as the same area (a community area, a ward, or a fixed distance).
4. **The comparison unit.** How centerlines are cut into segments, how long a segment is, which properties matching uses, and how crashes are matched (a 15 m buffer, or street name and address) and assigned at intersections.
5. **Exposure.** Whether the outcome is a count with exposure controls or a rate, and what measures exposure (Divvy trips need a routing model).
6. **Bus routes on treated streets.** Most painted, buffered and protected lanes installed from 2019 to 2024 run along a CTA bus route, and almost no greenways do: about 89 of 126 protected, 73 of 120 painted and 28 of 45 buffered segments, against 6 of 168 greenways, by a 15 m match to CTA's 2025 route geometry ([`6uva-a5ei`](https://data.cityofchicago.org/d/6uva-a5ei)) under a lane-class mapping that differs slightly from the recount's. A contrast between greenways and protected lanes is therefore partly one between side streets and bus streets. Whether bus presence is matched on, stratified by or controlled for, and whether scheduled bus trips per segment from GTFS measure it.
7. **Bus lanes as a competing treatment.** CTA's bus priority zones (2019 on 79th St, Chicago Ave, LaSalle St, Wacker Dr and Western Ave, with Chicago Ave improved in 2022) and the 2021 removal of the Loop's reverse-flow bus lanes change the same streets inside the study window ([Better Streets for Buses](https://www.transitchicago.com/betterstreetsforbuses/), [bus priority zones](https://www.transitchicago.com/newsprojects/bpz/)). No dated bus-lane dataset exists, so dates come from CTA's pages, ordinances and press releases. How segments with both treatments are handled.
