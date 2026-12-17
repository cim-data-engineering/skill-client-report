# Energy and water

Owns the energy and water section and its notes-band item. No operational impact row. Scaffold part: `energy-and-water`. Script: `scripts/energy_and_water.py`.

How much electricity and water the building used, month by month against the same months a year earlier, split by category where PEAK holds virtual meters, and electricity hour by hour across the last week. Every figure is one the reader can open in PEAK's meters page.

## Choices

Electricity and Water are options of the section prompt's second question. Either turns the section on, and it shows the utilities picked; asked for by name, it shows both.

## What you write

Nothing. When `report.py next` asks to confirm the meter groups, ask before making its calls. Report in chat, not on the page, what the script prints: a utility left out and why, meters left out of a total, days the meters read zero, a missing or thin category split, groups that add up to more than the total, likely copies, an unlikely unit, a card that shows an earlier month, and an hourly week that ends early.

## Scope

- **Site total**: the reportable streams of the utility's meters in PEAK, the meters PEAK totals the site by. A reportable meter under another reportable meter, through its parent or as a component of a reportable virtual meter, stays out of the total, so nothing counts twice. With no reportable meter the utility is left out and chat says to mark the meter that measures the site as reportable in PEAK; with neither utility the section is left out
- **Units**: electricity in kWh, MWh on a chart whose highest figure reaches 10,000 kWh; water in kL
- **Readings**: PEAK stamps a reading at the end of the period it covers, a monthly bill on the 1st after its month. Each reading counts in the site-local day and hour its period's midpoint falls in, the period being the stream's usual gap between readings
- **Windows**: the 6 month window, with the month to date where the report carries one, against the same days a year earlier. The month to date runs to the last day before the issue date with a full set of readings, in both years. A utility with fewer full days than the report's month to date keeps the column, empty, so its charts line up with the others, and the note says where its readings stop
- **Missing readings**: a day every meter in the total that reads daily or more often reads zero counts as missing, and chat names the meters and the dates. One meter reading zero while the rest read can be a supply that switched over or weather, as much as a meter that stopped, so those days count as zero; chat names a meter carrying a tenth or more of the use that reads zero 7 days or more running. A month holding under 95% of its readings, each stream weighted by its share of the use, is part: its axis label says so, the chart note says how many days are missing, and the cards pass over it. A month PEAK holds no readings for is left empty, never drawn as zero, and the note names it
- **Cards**: the latest month with a full set of readings, against the month before where that month is full too. A utility with no full month has no card
- **Categories**: the utility's virtual meters that the site total does not count. Every one that shares no meter with a smaller one is proposed, smallest first; one made by subtraction shares meters by design and is kept. `report.py next` asks the user to confirm them before their history is fetched, and `report.py plan --meter-groups` with their ids, or `none`, settles them. The five largest are drawn and the rest summed into Other. Where every group's meters sit under the meters the total counts, Other takes what the groups leave of the total too; elsewhere the note says the categories are metered apart from it. Groups covering under a fifth of the use leave a chart of mostly Other, and chat says so. With no virtual meter there is no category chart, and chat says to set one up per category in PEAK
- **Hourly**: the last seven days with a full set of readings, against the seven before, drawn only where every stream in the electricity total reads hourly or finer. Working hours come from the site in PEAK; a report planned with `--hours` draws none, since those hours belong to the run hours chart
- **Checks**: two meters reading the same every month are named as a likely copy; use a square metre a year outside 5 to 1,500 kWh or 0.02 to 10 kL is named as a likely wrong unit

## Display

- Section header: the statement names the utilities shown, "How much electricity and water the building used"; the date line gives the window "against the same months a year earlier"
- A **usage card** per utility, then, for electricity and then water: monthly use, use by category, and for electricity the hourly week
- **Monthly use**: grouped bars per the **chart** component, the year earlier in `chart-benchmark` before this year in `primary`, values on the bars. The note names the month to date's days, the days missing, and the months PEAK holds no readings for
- **Use by category**: the **category chart**, its months as the monthly chart's
- **Hourly**: the **hourly chart**, a day per column, the highest hour labelled
- Each chart closes with a chart source, "Source: PEAK meters", opening the meters page over the same days

## Links

The meters page, on the host of the site's `site_link`. `{meter_ids}` repeats `&meterIds={id}` for each meter drawn: the total's meters, or the groups'. `{start}` and `{end}` are site-local midnights in UTC, `2026-05-31T14:00:00.000Z`, the end the day after the last day drawn.

- Monthly: `/meters?utilityType={Electricity|Water}&aggregatePeriod=1%20month&siteId={{site_id}}{meter_ids}&consumptionTypes=Usage&startDate={start}&endDate={end}&groupBy=Meter&comparePrevious=Year`
- By category: `/meters?utilityType={Electricity|Water}&aggregatePeriod=1%20month&siteId={{site_id}}{meter_ids}&consumptionTypes=Usage&startDate={start}&endDate={end}&groupBy=Meter&chartType=stackedColumn&split=METER`
- Hourly: `/meters?utilityType=Electricity&aggregatePeriod=1%20hour&siteId={{site_id}}{meter_ids}&consumptionTypes=Usage&startDate={start}&endDate={end}&groupBy=Meter&comparePrevious=Week&chartType=line`

## Notes band item

- **Electricity and water use.** The sum of the meters marked reportable in PEAK, and what makes a month part. The script writes it

## Data

`calls()` is one `platform.nmi_numbers` call for every meter at the site, with its type, interval, parent, virtual meter make-up and reportable streams. `report.py next` then prints the `active_net` history calls: the total's meters over the window and the year before, the year before running a day past its end for a reading stamped just after midnight, and each group over the window alone. A call carries at most 55,000 readings, about 3 MB, so a 5-minute meter with three streams takes four calls for six months; meters are batched into one call where they fit. Most history responses come back as files, which are copied, never written out. Each is checked against its own call: a file holding another call's readings stops the build, since it would read as missing days.

Hands on "electricity and water use figures", or the one with a month to date, to the reporting window note. Takes the building size from the site facts.
