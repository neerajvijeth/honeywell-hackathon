"""Prepare the DOE Reference Medium Office IDF for real-time AEGIS co-sim.

Runs inside the container (needs eppy + the EnergyPlus IDD). Produces the
baseline building model deliverable (models/AEGIS_MediumOffice.idf):
- keep autosizing (Do Zone/System Sizing = Yes) so HVAC capacities are real,
- run the WEATHER run period (not design-day-only), full year so a live demo
  never runs the simulation out,
- 15-min timestep (4/hour) to match AEGIS's control cadence,
- enable ZoneAirContaminantBalance so live CO2 is really simulated,
- add the output variables AEGIS reads.
"""
import sys

IDD = "/app/software/EnergyPlusV26-1-0/Energy+.idd"
SRC = "/app/software/EnergyPlusV26-1-0/ExampleFiles/RefBldgMediumOfficeNew2004_Chicago.idf"
OUT = "/workspace_aegis/models/AEGIS_MediumOffice.idf"


def main():
    from eppy.modeleditor import IDF
    IDF.setiddname(IDD)
    idf = IDF(SRC)

    # --- SimulationControl: size, but run the WEATHER period as primary ---
    sc = idf.idfobjects["SimulationControl"][0]
    sc.Do_Zone_Sizing_Calculation = "Yes"
    sc.Do_System_Sizing_Calculation = "Yes"
    sc.Do_Plant_Sizing_Calculation = "Yes"
    sc.Run_Simulation_for_Sizing_Periods = "No"
    sc.Run_Simulation_for_Weather_File_Run_Periods = "Yes"

    # --- Timestep 4/hour (15 min) ---
    ts = idf.idfobjects["Timestep"]
    if ts:
        ts[0].Number_of_Timesteps_per_Hour = 4
    else:
        idf.newidfobject("Timestep", Number_of_Timesteps_per_Hour=4)

    # --- Full-year RunPeriod so the live sim never ends mid-demo ---
    rps = idf.idfobjects["RunPeriod"]
    for rp in list(rps):
        idf.removeidfobject(rp)
    idf.newidfobject(
        "RunPeriod",
        Name="AEGIS_FullYear",
        Begin_Month=1, Begin_Day_of_Month=1,
        End_Month=12, End_Day_of_Month=31,
        Day_of_Week_for_Start_Day="Sunday",
        Use_Weather_File_Holidays_and_Special_Days="Yes",
        Use_Weather_File_Daylight_Saving_Period="Yes",
        Apply_Weekend_Holiday_Rule="No",
        Use_Weather_File_Rain_Indicators="Yes",
        Use_Weather_File_Snow_Indicators="Yes",
    )

    # --- Real CO2: ZoneAirContaminantBalance + outdoor CO2 schedule ---
    if not idf.idfobjects["ScheduleTypeLimits"] or not any(
        s.Name == "Any Number" for s in idf.idfobjects["ScheduleTypeLimits"]
    ):
        idf.newidfobject("ScheduleTypeLimits", Name="Any Number")
    idf.newidfobject(
        "Schedule:Constant", Name="Outdoor_CO2_ppm",
        Schedule_Type_Limits_Name="Any Number", Hourly_Value=420.0,
    )
    existing_cb = idf.idfobjects["ZoneAirContaminantBalance"]
    for cb in list(existing_cb):
        idf.removeidfobject(cb)
    idf.newidfobject(
        "ZoneAirContaminantBalance",
        Carbon_Dioxide_Concentration="Yes",
        Outdoor_Carbon_Dioxide_Schedule_Name="Outdoor_CO2_ppm",
    )

    # --- Output variables AEGIS reads (timestep frequency) ---
    wanted = [
        "Zone Mean Air Temperature",
        "Zone Air Relative Humidity",
        "Zone Air CO2 Concentration",
        "Zone People Occupant Count",
        "Zone Air System Sensible Cooling Energy",
        "Zone Air System Sensible Heating Energy",
        "Zone Thermostat Cooling Setpoint Temperature",
    ]
    have = {(o.Variable_Name) for o in idf.idfobjects["Output:Variable"]}
    for v in wanted:
        if v not in have:
            idf.newidfobject("Output:Variable", Key_Value="*", Variable_Name=v, Reporting_Frequency="Timestep")

    import os
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    idf.saveas(OUT)
    print("WROTE", OUT)

    # sanity: object counts
    print("SimulationControl.Run_Weather =", idf.idfobjects["SimulationControl"][0].Run_Simulation_for_Weather_File_Run_Periods)
    print("RunPeriods =", len(idf.idfobjects["RunPeriod"]))
    print("Timestep =", idf.idfobjects["Timestep"][0].Number_of_Timesteps_per_Hour)
    print("ZoneAirContaminantBalance =", len(idf.idfobjects["ZoneAirContaminantBalance"]))
    print("Zones =", len(idf.idfobjects["Zone"]))


if __name__ == "__main__":
    main()
