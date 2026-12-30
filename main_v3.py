"""
main_v3.py
-----------
V3 adaptation of the interactive menu from dwarf_test_apiV2/main.py, on
the same skeleton (text menu, sub-menus, loop) but wired to the V3
functions verified in this repo (see MIGRATION_V3.md for details on each).

Focuses on the CAMERA part (the bulk of the work done so far) and the
general functions that are already solid (connection, motor joystick,
status). Full astro GOTO/stacking is not covered here yet (next step of
the project) - only entering astro/DSO mode and the associated settings
(stackCount, auto calibration) are available.

Notable differences from dwarf_test_apiV2/main.py:
- No Bluetooth connection through this menu: run connect_bluetooth_cmd.py
  (or the web mode) separately first, THEN this script.
- Reading parameters goes through the live HTTP API
  (perform_read_camera_params_http_v3), not the old V2 commands
  CMD_CAMERA_TELE_GET_ALL_PARAMS (confirmed unresponsive in V3) - allow a
  few seconds after connecting before the first call (see MIGRATION_V3.md,
  "warm-up period").
- Entering a mode (photo/astro/burst/video/timelapse) is explicit and
  required before using the corresponding functions - unlike V2 where
  opening the camera was enough for everything. Reminder: you need to
  switch the technique (tech) again every time you change the type of
  shot (photo/burst/video/timelapse), even within mode 1 "Normal".

Usage:
    python connect_bluetooth_cmd.py --ssid "..." --pwd "..."   # once
    python main_v3.py
"""

import json
import time
import configparser

import dwarf_python_api.lib.my_logger as log
from dwarf_python_api.lib.dwarf_utils import parse_dec_to_float, parse_ra_to_float
from dwarf_python_api.lib.dwarf_utils import (
    set_HostMaster,
    perform_time,
    perform_timezone,
    perform_set_location,
    perform_get_device_state_info,
    perform_enter_photo_mode,
    perform_enter_astro_mode,
    perform_enter_shooting_mode,
    perform_set_exposure_by_name_v3,
    perform_set_gain_v3,
    perform_set_gain_by_camera_v3,
    perform_set_wb_v3,
    perform_set_wb_preset_by_name_v3,
    perform_set_brightness_v3,
    perform_set_contrast_v3,
    perform_set_saturation_v3,
    perform_set_hue_v3,
    perform_set_sharpness_v3,
    perform_set_ir_filter_v3,
    perform_set_astro_ir_filter_v3,
    perform_set_burst_count_v3,
    perform_set_burst_interval_by_name_v3,
    perform_set_timelapse_interval_by_name_v3,
    perform_set_timelapse_duration_by_name_v3,
    perform_read_camera_params_http_v3,
    perform_set_astro_auto_calibration_v3,
    perform_takePhoto,
    perform_start_burst_v3,
    perform_stop_burst_v3,
    perform_start_record_v3,
    perform_stop_record_v3,
    perform_start_timelapse_v3,
    perform_stop_timelapse_v3,
    perform_auto_focus_v3,
    perform_motor_joystick_v3,
    perform_motor_joystick_stop_v3,
    motor_action,
    perform_get_motor_position_full,
    perform_motor_run_to_v3,
    perform_disconnect,
    perform_reboot,
    perform_powerdown,
    perform_set_astro_exposure_by_name_v3,
    perform_set_astro_gain_v3,
    perform_read_astro_stacking_status_v3,
    perform_set_astro_stack_count_v3,
    perform_set_astro_mosaic_count_v3,
    perform_set_astro_stack_binning_v3,
    perform_set_astro_stack_format_v3,
    perform_start_mosaic_v3,
    perform_takeAstroPhoto,
    perform_stopAstroPhoto,
    perform_calibration,
    perform_stop_calibration,
    perform_start_autofocus,
    perform_stop_autofocus,
    start_polar_align,
    stop_polar_align,
    perform_goto,
    perform_goto_stellar,
    perform_stop_goto,
    perform_waitEndAstroPhoto,
    perform_GoLive,
    perform_decoding_test,
    perform_decode_wireshark,
    perform_takeWidePhoto,
    perform_takeAstroWidePhoto,
    perform_stopAstroWidePhoto,
    perform_waitEndAstroWidePhoto,
    perform_powerOpenRGB,
    perform_powerCloseRGB,
    perform_powerIndOn,
    perform_powerIndOff,
    read_camera_exposure,
    read_camera_gain,
    read_camera_IR,
    read_camera_count,
    read_camera_wide_exposure,
    read_camera_wide_gain,
    perform_sync_shooting_schedule,
    perform_enter_panorama_mode,
    perform_set_panorama_grid_v3,
    perform_panorama_grid,
    perform_start_panorama_by_euler_range,
    perform_start_panorama_framing,
    perform_update_panorama_framing_rect,
    perform_start_panorama_grid,
    perform_stop_panorama,
    perform_get_panorama_state,
    perform_save_panorama_preview,
    panorama_rect_from_degrees,
)
from dwarf_python_api.get_live_data_dwarf import get_live_data

from dwarf_python_api.lib.data_utils import (
    allowed_exposures,
    allowed_exposuresD3,
    allowed_exposuresMini,
    allowed_ir_filter,
    allowed_ir_filterD2,
    allowed_ir_filterMini,
)
from dwarf_python_api.lib.data_wide_utils import (
    allowed_wide_exposures,
    allowed_wide_exposuresD3,
    allowed_wide_exposuresMini,
)
import dwarf_python_api.get_config_data
from dwarf_python_api.lib.websockets_utils import get_client_status
from dwarf_python_api.lib.dwarf_utils import perform_check_restackable, perform_start_restack, get_task_state
from dwarf_python_api.lib.dwarf_utils import (
    read_bluetooth_ble_wifi_type,
    read_bluetooth_autoAP,
    read_bluetooth_country_list,
    read_bluetooth_country,
    read_bluetooth_ble_psd,
    read_bluetooth_autoSTA,
    read_bluetooth_ble_STA_ssid,
    read_bluetooth_ble_STA_pwd,
)
from dwarf_ble_connect.connect_bluetooth import connect_bluetooth
from dwarf_ble_connect.lib.connect_direct_bluetooth import connect_ble_direct_dwarf


# ---------------------------------------------------------------------------
# Main menu
# ---------------------------------------------------------------------------

def display_menu():
    print("")
    print("----------------------------------")
    print("    Dwarf API V3 - Test Menu      ")
    print("  ( First use menu B with B1 or B2")
    print("    for bluetooth connection )    ")
    print("----------------------------------")
    print("1. Full connection (MASTER LOCK + time/timezone)")
    print("2. Diagnostic (GET_DEVICE_STATE_INFO)")
    print("B. Bluetooth Functions")
    print("C. Camera Functions")
    print("A. Astro Functions (GOTO, calibration, EQ, stacking)")
    print("M. Motor Functions (Polar Position, joystick)")
    print("L. Light Functions (RGB / power indicator)")
    print("N. Panorama Functions (grid / manual framing)")
    print("I. Get Live Image Data Function")
    print("S. Show status (get_client_status)")
    print("D. Force Disconnection")
    print("P. Power Off The Dwarf")
    print("R. Reboot the Dwarf")
    print("T. Test Frames Decoding")
    print("0. Exit")


def display_menu_test():
    print("")
    print("------------------")
    print("T1. Decoding Test Frames 1")
    print("T2. Decoding Test Frames 2")
    print("T3. Decoding Test Frames 3")
    print("T4. Decoding All Test Frames")
    print("D. Decoding Unmasked Wireshark Frame")
    print("S. Testing Schedule Fonctions")
    print("SM. Testing Schedule Mosaic Fonctions")
    print("0. Return")


def get_user_choice():
    try:
        return input("Enter your choice (1,2,B,C,A,M,L,N,I,S,D,P,R) or 0 to exit: ")
    except KeyboardInterrupt:
        print("Operation interrupted by the user (CTRL+C).")
        return '0'


def get_user_choice_test():
    try:
        choice = input("Enter your choice (T1 to T4) or D or S or SM or 0 to return to main menu: ")
    except KeyboardInterrupt:
        print("Operation interrupted by the user (CTRL+C).")
        choice = '0'
    return choice


def option_1():
    print("=== Full connection ===")
    if not set_HostMaster():
        log.warning("MASTER LOCK: no response (expected on V3, non-blocking).")
    perform_time()
    perform_timezone()
    perform_set_location()
    log.success("Connection complete. Wait a few seconds (firmware warm-up)"
                " before using Camera functions that read live state.")


def option_2():
    print("=== Diagnostic GET_DEVICE_STATE_INFO ===")
    print("(details - shooting_mode_and_techs, battery, focus, etc. -")
    print(" are printed in the logs, NOTICE/INFO level)")
    result = perform_get_device_state_info()
    print(f"Return code: {result}")


def option_D():
    print("=== Force Disconnection ===")
    perform_disconnect()


def option_P():
    confirm = input("Confirm powering off the Dwarf? (y/N): ")
    if confirm.lower() == 'y':
        perform_powerdown()


def option_R():
    confirm = input("Confirm rebooting the Dwarf? (y/N): ")
    if confirm.lower() == 'y':
        perform_reboot()


def option_S():
    print("=== Status (get_client_status) ===")
    status = get_client_status()
    print(json.dumps(status, indent=4))


def option_T():
    print("You selected Option T: Do Tests..")
    choice_test()
    # Add your Option T functionality here


def option_20():
    print("You selected Option T1: Decoding Test Frames 1")
    print("")
    # Add your Option T1 functionality here
    perform_decoding_test(True, False, False)


def option_21():
    print("You selected Option T2: Decoding Test Frames 2")
    print("")
    # Add your Option T2 functionality here
    perform_decoding_test(False, True, False)


def option_22():
    print("You selected Option T3: Decoding Test Frames 3")
    print("")
    # Add your Option T3 functionality here
    perform_decoding_test(False, False, True)


def option_23():
    print("You selected Option T4: Decoding Test All Frames")
    print("")
    # Add your Option T4 functionality here
    perform_decoding_test(True, True, True)


def option_24():
    print("You selected Option D. Decoding Unmasked Wireshark Frame")
    print("")
    # Add your Option D1 functionality here
    return input_frame(False)

def option_25():
    print("You selected Option S. Testing Schedule Frame")
    print("")

    # timestamp Epoch actual in ms
    now_ms = int(time.time() * 1000)

    start_ms = now_ms + 900000      # In 15 minutes
    end_ms = start_ms + (3600*1000) # Duration 1 hour

    dwarf_model_id = dwarf_python_api.get_config_data.get_config_data().get('dwarf_id')
    print(f"dwarf_model_id: {dwarf_model_id}")

    # Test object provided without numeric indexes (name only) and dates in ms
    input_schedule = {
        "scheduleId": "test_session_2026_09.Android",
        "scheduleName": "Session Test Vega",
        "deviceId":  int(dwarf_model_id),
        "startTime": start_ms,
        "endTime": end_ms,
        "paramsMode": 0,
        "params": {
            "longitude": -1.695556,
            "latitude": 47.328951,
            "cityName": "Vigneux-de-Bretagne",
            "focusMode": 0
        },
        "shooting_tasks": [
            {
                "name": "Véga - HIP 91262",
                "ra": 18.615813,
                "dec": 38.791145,
                "startTime": start_ms,
                "endTime": end_ms,
                # On ne fournit PAS les index pour tester la résolution automatique
                "shutterName": "90",
                "gainName": "40",
                "filterModeName": "Astro Filter",
                "count": 0,
                "stacked": 0,
                "isMosaicMode": False
            }
        ]
    }

    # Starting Test
    success = perform_sync_shooting_schedule(input_schedule)
    
    if success:
        print("\n>>> TEST SUCCESSFUL: The function executes and generates the expected message.")
    else:
        print("\n>>> TEST FAILED.")
        
    return

def option_26():
    print("You selected Option S. Testing Schedule Mosaic Frame")
    print("")

    # timestamp Epoch actual in ms
    now_ms = int(time.time() * 1000)

    start_ms = now_ms + (3600*1000*2) # In 2 hours
    end_ms = start_ms + (3600*1000) # Duration 1 hour

    dwarf_model_id = dwarf_python_api.get_config_data.get_config_data().get('dwarf_id')
    print(f"dwarf_model_id: {dwarf_model_id}")

    # Test object provided without numeric indexes (name only) and dates in ms
    input_schedule = {
        "scheduleId": "test_mosaic_2026_09.Android",
        "scheduleName": "Session Test Vega",
        "deviceId":  int(dwarf_model_id),
        "startTime": start_ms,
        "endTime": end_ms,
        "paramsMode": 0,
        "params": {
            "longitude": -1.695556,
            "latitude": 47.328951,
            "cityName": "Vigneux-de-Bretagne",
            "focusMode": 0
        },
        "shooting_tasks": [
            {
                "name": "Véga - HIP 91262",
                "ra": 18.615813,
                "dec": 38.791145,
                "startTime": start_ms,
                "endTime": end_ms,
                # On ne fournit PAS les index pour tester la résolution automatique
                "shutterName": "90",
                "gainName": "40",
                "filterModeName": "Astro Filter",
                "count": 0,
                "stacked": 0,
                "isMosaicMode": True,
                "horizontalScale": 150,
                "verticalScale": 120,
            }
        ]
    }

    # Starting Test
    success = perform_sync_shooting_schedule(input_schedule)
    
    if success:
        print("\n>>> TEST SUCCESSFUL: The function executes and generates the expected message.")
    else:
        print("\n>>> TEST FAILED.")
        
    return


# ---------------------------------------------------------------------------
# Input validation helpers - avoid silently sending a wrong/garbage value
# ---------------------------------------------------------------------------
# IMPORTANT for exposure: get_exposure_index_by_name()/
# get_wide_exposure_index_by_name() silently fall back to the table's
# default index if the name isn't found - so a typo currently resets
# exposure to its default value with NO warning at all. Validate here
# first so a bad name is caught and reported instead.

def _exposure_table_for(dwarf_id, camera):
    """Returns the AllowedExposures* table matching (dwarf_id, camera)."""
    if camera == "wide":
        if str(dwarf_id) == "5":
            return allowed_wide_exposuresMini
        elif str(dwarf_id) == "3":
            return allowed_wide_exposuresD3
        else:
            return allowed_wide_exposures
    else:
        if str(dwarf_id) == "5":
            return allowed_exposuresMini
        elif str(dwarf_id) == "3":
            return allowed_exposuresD3
        else:
            return allowed_exposures


def validate_exposure_name(name, dwarf_id, camera):
    """Checks that `name` is one of the valid exposure names for this
    device/camera. Returns True if valid, otherwise prints the list of
    valid names and returns False (caller should not proceed)."""
    table = _exposure_table_for(dwarf_id, camera)
    valid_names = [v["name"] for v in table.values]
    if name in valid_names:
        return True
    print(f"Invalid exposure name '{name}' for dwarf_id={dwarf_id}, camera={camera}.")
    print(f"Valid values: {', '.join(valid_names)}")
    return False


def validate_gain_value(value, mode, dwarf_id, camera):
    """Sanity range check for a gain value before sending it (V3 gain is
    a direct value, not a table index, so there is no discrete list to
    check against - only known min/max bounds, per device/mode/camera,
    read from the official app's own UI limits.

    Confirmed ranges (Aug 2026):
    - D3 tele:  normal 0-240   / astro 40-240
    - D3 wide:  normal 0-240   / astro 0-240    (no 40 floor on wide)
    - Mini tele: normal 0-240  / astro 40-240   (same as D3 tele)
    - Mini wide: normal 40-2500 (!) / astro 40-240
      The 2500 ceiling in Mini wide normal mode is confirmed (not a typo)
      - a full order of magnitude above every other range here, possibly
      a different gain scale/unit for that specific sensor/mode.
    - Dwarf II: not confirmed - falls back to the same bounds as tele/D3.
    """
    if camera == "wide" and dwarf_id == "3":
        min_v, max_v = (0, 240)
    elif camera == "wide" and dwarf_id == "5":
        if mode == 2:
            min_v, max_v = (40, 240)
        else:
            min_v, max_v = (40, 2500)
    elif mode == 2:
        min_v, max_v = (40, 240)
    else:
        min_v, max_v = (0, 240)
    if min_v <= value <= max_v:
        return True
    print(f"Invalid gain value {value}: expected between {min_v} and {max_v} for mode={mode}, dwarf_id={dwarf_id}, camera={camera}.")
    return False


def update_config(longitude, latitude, timezone):
    """Saves the observer's longitude/latitude/timezone to config.ini -
    required by perform_goto_stellar() (solar system targets) before it
    can compute the target's position. Ported from the original
    dwarf_test_apiV2/main.py (unchanged - plain config.ini write, no V3
    protocol involved)."""
    config = configparser.ConfigParser(interpolation=None)
    config.read('config.ini')
    if 'CONFIG' not in config:
        config['CONFIG'] = {}
    config['CONFIG']['LONGITUDE'] = longitude
    config['CONFIG']['LATITUDE'] = latitude
    config['CONFIG']['TIMEZONE'] = timezone
    with open('config.ini', 'w') as config_file:
        config.write(config_file)


def input_test():
    user_longitude = input("Enter your Longitude: ")
    print("You entered:", user_longitude)
    user_latitude = input("Enter your Latitude: ")
    print("You entered:", user_latitude)
    user_timezone = input("Enter your TimeZone: ")
    print("You entered:", user_timezone)
    print("")
    update_config(user_longitude, user_latitude, user_timezone)


def input_manual_target():
    target_name = input("Enter a name for the target: ")
    print("You entered:", target_name)
    manual_RA = input("Enter the Right Ascension (hr:mm:ss.s) or decimal: ")
    print("You entered:", manual_RA)
    try:
        decimal_RA = float(manual_RA)
    except ValueError:
        decimal_RA = parse_ra_to_float(manual_RA)
    print("Converted to:", decimal_RA)
    manual_declination = input("Enter the Declination (<sign>deg:mm:ss.s) or decimal: ")
    print("You entered:", manual_declination)
    try:
        decimal_Dec = float(manual_declination)
    except ValueError:
        decimal_Dec = parse_dec_to_float(manual_declination)
    print("Converted to:", decimal_Dec)
    print("")
    go_goto = input("Press Enter to continue or 0 to exit: ")
    if (go_goto !="0"):
        # Convert to decimal value if not enterered
        perform_goto(decimal_RA, decimal_Dec, target_name)
    else:
        exit


def input_frame(masked):
    user_frame = input("Enter the wireshark capture frame payload data (option copy as C String) or 0 to return to previous menu: ")
    user_maskedcode = ""
    if (user_frame == "0"):
      return '0'
    else:
      print("You entered:", user_frame)
      if (masked):
          user_maskedcode = input("Enter the masked code: ")
          print("You entered:", user_maskedcode)
      perform_decode_wireshark(user_frame, masked, user_maskedcode)
      input_frame(masked)
      return ''


# ---------------------------------------------------------------------------
# Bluetooth sub-menu
# ---------------------------------------------------------------------------

def display_menu_bluetooth():
    print("")
    print("------------------ BLUETOOTH ------------------")
    print("B1. Connect via Bluetooth (direct/command-line mode)")
    print("B2. Connect via Bluetooth (web browser mode)")
    print("B3. Show saved Bluetooth configuration")
    print("B4. Edit WiFi SSID / password / Bluetooth password")
    print("0.  Return")


def get_user_choice_bluetooth():
    try:
        return input("Enter your choice (B1 to B4) or 0 to return: ")
    except KeyboardInterrupt:
        print("Operation interrupted by the user (CTRL+C).")
        return '0'


def _after_bluetooth_connect(success):
    """V3 sequence to run right after a successful Bluetooth connection
    (same logic as connect_bluetooth_cmd.py): MASTER LOCK + time/timezone.
    """
    if not success:
        log.error("Bluetooth -> WiFi connection failed.")
        return
    log.success("Bluetooth -> WiFi connection succeeded. IP saved in config.ini")
    option_1()


def option_B1():
    print("=== Direct Bluetooth connection (command line) ===")
    ble_psd = read_bluetooth_ble_psd() or "DWARF_12345678"
    ble_STA_ssid = read_bluetooth_ble_STA_ssid() or input("Target WiFi network SSID: ").strip()
    ble_STA_pwd = read_bluetooth_ble_STA_pwd() or input("Target WiFi network password: ").strip()
    select = input("Exact device name if several are detected (empty = auto): ").strip()

    result = connect_ble_direct_dwarf(ble_psd, ble_STA_ssid, ble_STA_pwd, select)
    _after_bluetooth_connect(result)


def option_B2():
    print("=== Bluetooth connection via web browser ===")
    print("(opens a local server + web page for BLE pairing from the browser)")
    result = connect_bluetooth()
    _after_bluetooth_connect(result)


def option_B3():
    print("=== Saved Bluetooth configuration (config.ini) ===")
    if (v := read_bluetooth_ble_wifi_type()) is not None:
        print(f"AP WiFi type: {'5G' if v == '0' else '2.4G'}")
    if (v := read_bluetooth_autoAP()) is not None:
        print(f"AP auto-start: {'no' if v == '0' else 'yes'}")
    if (v := read_bluetooth_country_list()) is not None:
        print(f"Country configuration: {'no' if v == '0' else 'yes'}")
    if (v := read_bluetooth_country()):
        print(f"Country: {v}")
    if (v := read_bluetooth_ble_psd()):
        print(f"Bluetooth password: {v}")
    if (v := read_bluetooth_autoSTA()) is not None:
        print(f"STA auto-start: {'no' if v == '0' else 'yes'}")
    if (v := read_bluetooth_ble_STA_ssid()):
        print(f"WiFi SSID (STA): {v}")
    if (v := read_bluetooth_ble_STA_pwd()):
        print(f"WiFi password (STA): {v}")


def option_B4():
    print("=== Edit WiFi SSID / password / Bluetooth password ===")
    print("(leave blank to leave a field unchanged)")
    ssid = input(f"New WiFi SSID [{read_bluetooth_ble_STA_ssid() or ''}]: ").strip()
    pwd = input("New WiFi password: ").strip()
    ble_psd = input(f"New Bluetooth password [{read_bluetooth_ble_psd() or 'DWARF_12345678'}]: ").strip()

    config = configparser.ConfigParser(interpolation=None)
    config.read('config.ini')
    if 'CONFIG' not in config:
        config['CONFIG'] = {}
    if ssid:
        config['CONFIG']['BLE_STA_SSID'] = ssid
    if pwd:
        config['CONFIG']['BLE_STA_PWD'] = pwd
    if ble_psd:
        config['CONFIG']['BLE_PSD'] = ble_psd
    if ssid or pwd or ble_psd:
        with open('config.ini', 'w') as f:
            config.write(f)
        log.success("Bluetooth configuration updated in config.ini")
    else:
        print("No changes made.")


def choice_bluetooth():
    while True:
        display_menu_bluetooth()
        choice = get_user_choice_bluetooth().upper()
        actions = {'B1': option_B1, 'B2': option_B2, 'B3': option_B3, 'B4': option_B4}
        if choice == '0':
            print("Return to the main menu")
            break
        elif choice in actions:
            actions[choice]()
        else:
            print("Invalid choice. Please enter a correct value.")


# ---------------------------------------------------------------------------
# Camera sub-menu
# ---------------------------------------------------------------------------

def display_menu_camera():
    print("")
    print("------------------ CAMERA ------------------")
    print("C1.  Enter Simple Photo mode (mode=1, tech=1)")
    print("C2.  Enter astro mode (mode=8, Sun - see Astro submenu A13/A14 for DSO/Moon/Planet)")
    print("C3.  Read all current parameters (live HTTP API)")
    print("C4.  Set exposure (by name, e.g. 0.5, 1/1000) - tele or wide")
    print("C5.  Set gain (raw displayed value) - tele or wide")
    print("C6.  Set white balance - Kelvin temperature (2800-7500)")
    print("C7.  Set white balance - preset (Incandescent, Fluorescent, ...)")
    print("C8.  Set brightness/contrast/saturation/hue/sharpness")
    print("C9.  Set IR filter (VIS Filter / Astro Filter / Duo-Band Filter)")
    print("C10. Set burst settings (photo count + interval)")
    print("C11. Set timelapse settings (interval + total duration)")
    print("C12. Take one photo only")
    print("C13. Start/Stop a burst")
    print("C14. Start/Stop a video recording")
    print("C15. Start/Stop a timelapse")
    print("C16. Autofocus (normal/photo mode)")
    print("C17. Astro: set stackCount/mosaicCount")
    print("C18. Astro: enable/disable auto calibration")
    print("C19. Read saved config camera data (config.ini)")
    print("C20. Input camera data into config.ini")
    print("C21. Read current Dwarf camera data (live, tele+wide)")
    print("C22. Import saved config camera data into the Dwarf")
    print("0.   Return")


def get_user_choice_camera():
    try:
        return input("Enter your choice (C1 to C22) or 0 to return: ")
    except KeyboardInterrupt:
        print("Operation interrupted by the user (CTRL+C).")
        return '0'


def option_C1():
    print("=== Entering Simple Photo mode ===")
    perform_enter_photo_mode()


def option_C2():
    print("=== Entering astro mode (mode=2, DSO) ===")
    print("use the Astro submenu for others choice")
    perform_enter_astro_mode()


def option_C3():
    print("=== Reading current parameters (live HTTP API) ===")
    mode_id = input("modeId to query (1=Normal, 2=DSO, default 1): ").strip() or "1"
    result = perform_read_camera_params_http_v3(int(mode_id))
    if result is False:
        print("Read failed (see logs for HTTP details).")
    else:
        print(json.dumps(result, indent=2, default=str))


def option_C4():
    print("=== Setting exposure ===")
    camera_choice = input("Camera: tele/wide (default tele): ").strip() or "tele"
    dwarf_id = dwarf_python_api.get_config_data.get_config_data().get('dwarf_id')
    dwarf_id_str = dwarf_python_api.get_config_data.config_to_dwarf_id_str(dwarf_id) or "2"
    name = input("Exposure name (e.g. 0.5, 1/1000, 1/30): ").strip()
    if name and validate_exposure_name(name, dwarf_id_str, camera_choice):
        perform_set_exposure_by_name_v3(name, dwarf_id=dwarf_id_str, camera=camera_choice)


def option_C5():
    print("=== Setting gain ===")
    camera_choice = input("Camera: tele/wide (default tele): ").strip() or "tele"
    dwarf_id = dwarf_python_api.get_config_data.get_config_data().get('dwarf_id')
    dwarf_id_str = dwarf_python_api.get_config_data.config_to_dwarf_id_str(dwarf_id) or "2"
    value = input("Gain value (displayed number, e.g. 50): ").strip()
    if value and value.lstrip('-').isdigit() and validate_gain_value(int(value), mode=1, dwarf_id=dwarf_id_str, camera=camera_choice):
        perform_set_gain_by_camera_v3(int(value), dwarf_id=dwarf_id_str, camera=camera_choice)
    elif value:
        print(f"Invalid gain value '{value}': must be a whole number.")


def option_C6():
    print("=== White balance - Kelvin temperature ===")
    value = input("Temperature in Kelvin (2800-7500): ").strip()
    if value:
        perform_set_wb_v3(int(value), mode=0)


def option_C7():
    print("=== White balance - preset ===")
    print("Options: Incandescent, Warm Fluorescent, Fluorescent, Sunlight, Cloudy, Shadow, Twilight")
    name = input("Preset name: ").strip()
    if name:
        perform_set_wb_preset_by_name_v3(name)


def option_C8():
    print("=== Brightness/contrast/saturation/hue/sharpness ===")
    print("(leave blank to leave a field unchanged, range -100 to 100"
          " except hue -180/180 and sharpness 0/100)")
    b = input("Brightness: ").strip()
    c = input("Contrast: ").strip()
    s = input("Saturation: ").strip()
    h = input("Hue: ").strip()
    sh = input("Sharpness: ").strip()
    if b: perform_set_brightness_v3(int(b))
    if c: perform_set_contrast_v3(int(c))
    if s: perform_set_saturation_v3(int(s))
    if h: perform_set_hue_v3(int(h))
    if sh: perform_set_sharpness_v3(int(sh))


def option_C9():
    print("=== IR filter ===")
    dwarf_id = dwarf_python_api.get_config_data.get_config_data().get('dwarf_id')
    dwarf_id_str = dwarf_python_api.get_config_data.config_to_dwarf_id_str(dwarf_id) or "2"
    # Per-model table (user-caught Sep 2026: get_ir_filter_index_by_
    # name() only ever checks allowed_ir_filter, the D3 table - typing
    # a D2/Mini-only name like IR_PASS/DARK there would silently fall
    # back to D3's own default index instead of the right one, so this
    # picks the correct table directly rather than going through that
    # generic lookup).
    if dwarf_id_str == "2":
        table = allowed_ir_filterD2
    elif dwarf_id_str == "5":
        table = allowed_ir_filterMini
    else:
        table = allowed_ir_filter
    print("Options:", ", ".join(v["name"] for v in table.values))
    name = input("Filter name: ").strip()
    if not name:
        return
    found = next((v for v in table.values if v["name"] == name), None)
    if found is None:
        print(f"Invalid filter name '{name}' for dwarf_id={dwarf_id_str}.")
        return
    index = found["index"]
    # Modern mechanism confirmed Sep 2026 (D2/D3/Mini, three separate
    # network captures - see protocol-learnings.md): CMD_PARAM_SET_
    # GENERAL_INT_PARAM (16703), same param_id/values on all three
    # models, only the name set differs. Default here so day-to-day
    # manual testing exercises what the official app actually uses;
    # the legacy CMD_CAMERA_TELE_SET_IRCUT (10031) is kept as an
    # explicit option since it still works too and remains useful for
    # comparison/protocol debugging.
    mechanism = input("Mechanism - 1=legacy IRCUT, 2=modern GENERAL_INT_PARAM (default): ").strip()
    if mechanism == "1":
        perform_set_ir_filter_v3(index)
    else:
        perform_set_astro_ir_filter_v3(index)


def option_C10():
    print("=== Burst settings ===")
    count = input("Number of photos (e.g. 5): ").strip()
    interval = input("Interval (name, e.g. 2 s, Off): ").strip()
    if count:
        perform_set_burst_count_v3(int(count))
    if interval:
        perform_set_burst_interval_by_name_v3(interval)
    print("Remember to switch to tech=3 (perform_enter_shooting_mode(1, 3))"
          " before triggering the burst (option C13).")


def option_C11():
    print("=== Timelapse settings ===")
    interval = input("Interval (name, e.g. 4 s): ").strip()
    duration = input("Total duration (name, e.g. 2 min, leave blank for unlimited): ").strip()
    if interval:
        perform_set_timelapse_interval_by_name_v3(interval)
    if duration:
        perform_set_timelapse_duration_by_name_v3(duration)
    print("Remember to switch to tech=5 (perform_enter_shooting_mode(1, 5))"
          " before triggering the timelapse (option C15).")


def option_C12():
    print("=== Simple photo ===")
    camera_choice = input("Camera: tele/wide (default tele): ").strip() or "tele"
    action = perform_takeWidePhoto if camera_choice == "wide" else perform_takePhoto
    if action():
        log.success("Photo taken successfully.")
    else:
        log.error("Failed to take the photo.")


def option_C13():
    print("=== Burst ===")
    choice = input("S(tart) / T(op, i.e. stop)? ").strip().upper()
    if choice == 'S':
        perform_start_burst_v3()
    elif choice == 'T':
        perform_stop_burst_v3()


def option_C14():
    print("=== Video recording ===")
    choice = input("S(tart) / T(op, i.e. stop)? ").strip().upper()
    if choice == 'S':
        perform_start_record_v3()
    elif choice == 'T':
        perform_stop_record_v3()


def option_C15():
    print("=== Timelapse ===")
    choice = input("S(tart) / T(op, i.e. stop)? ").strip().upper()
    if choice == 'S':
        perform_start_timelapse_v3()
    elif choice == 'T':
        perform_stop_timelapse_v3()


def option_C16():
    print("=== Autofocus (normal/photo mode) ===")
    perform_auto_focus_v3()

def option_C17():
    print("=== Astro: stackCount / mosaicCount ===")
    camera_choice = input("Camera: tele/wide (default tele): ").strip() or "tele"
    stack = input("Number of subframes to stack (1-999, blank = skip): ").strip()
    mosaic = input("Number of subframes per panels (1-249, blank = skip, tele only): ").strip()
    if stack:
        perform_set_astro_stack_count_v3(int(stack), camera=camera_choice)
    if mosaic:
        perform_set_astro_mosaic_count_v3(int(mosaic))


def option_C18():
    print("=== Astro: auto calibration ===")
    print("NOT CONFIRMED by direct network capture (see MIGRATION_V3.md)")
    choice = input("Enable (y) / Disable (n)? ").strip().lower()
    if choice == 'y':
        perform_set_astro_auto_calibration_v3(True)
    elif choice == 'n':
        perform_set_astro_auto_calibration_v3(False)


# ---------------------------------------------------------------------------
# Config file (config.ini) camera data - ported from the original V2 test
# app (dwarf_test_apiV2/main.py, options C1/C2/C3/C4). C1 and C2 are
# unchanged (pure config.ini read/write, no protocol dependency). C3/C4
# are adapted for V3: reading now uses the live HTTP API instead of the
# non-responsive V2 GET_ALL_PARAMS commands, and writing uses the
# confirmed V3 exposure/gain/IR functions where available.
# ---------------------------------------------------------------------------

def validate_input(input_str, min_val, max_val):
    """Accepts a plain number or a fraction like '1/10' and checks it
    falls within [min_val, max_val]."""
    try:
        if '/' in input_str:
            numerator, denominator = input_str.split("/")
            numerator = int(numerator)
            denominator = int(denominator)
            if denominator == 0:
                print("Invalid input. Denominator cannot be zero.")
                return False
            value = numerator / denominator
        else:
            value = float(input_str)
        return min_val <= value <= max_val
    except ValueError:
        print("Invalid input. Please provide a valid integer or fraction.")
        return False


def update_cameraconfig(camera_exposure, camera_gain, camera_IR, camera_binning,
                         camera_format, camera_count, camera_wide_exposure, camera_wide_gain):
    config = configparser.ConfigParser(interpolation=None)
    config.read('config.ini')
    if camera_exposure:
        config['CONFIG']['EXPOSURE'] = camera_exposure
    if camera_gain:
        config['CONFIG']['GAIN'] = camera_gain
    if camera_IR:
        config['CONFIG']['IRCUT'] = camera_IR
    if camera_binning:
        config['CONFIG']['BINNING'] = camera_binning
    if camera_format:
        config['CONFIG']['FORMAT'] = camera_format
    if camera_count:
        config['CONFIG']['COUNT'] = camera_count
    if camera_wide_exposure:
        config['CONFIG']['WIDE_EXPOSURE'] = camera_wide_exposure
    if camera_wide_gain:
        config['CONFIG']['WIDE_GAIN'] = camera_wide_gain
    with open('config.ini', 'w') as config_file:
        config.write(config_file)


def option_C19():
    """Read Saved Config Camera Data (unchanged from V2) - displays the
    camera settings currently stored in config.ini, without touching the
    device."""
    print("=== Read saved config camera data ===")
    data_config = dwarf_python_api.get_config_data.get_config_data()
    dwarf_id = data_config['dwarf_id']
    print("The values in the Config File are : ")
    print("-----------------------------------")
    if (camera_exposure := read_camera_exposure()):
        print("the exposure is:", camera_exposure)
    if (camera_gain := read_camera_gain()):
        print("the gain is:", camera_gain)
    if (camera_IR := read_camera_IR()):
        if dwarf_python_api.get_config_data.config_to_dwarf_id_str(dwarf_id) == "2":
            print("the IR value is:", "IRCut" if camera_IR == "0" else "IRPass")
        elif dwarf_python_api.get_config_data.config_to_dwarf_id_str(dwarf_id) == "5":
            print("the IR value is:", "DARK" if camera_IR == "0" else "ASTRO" if camera_IR == "1" else "DUAL-BAND")
        else:
            print("the IR value is:", {"0": "VIS", "1": "ASTRO"}.get(camera_IR, "DUAL-BAND"))
    if (camera_count := read_camera_count()):
        print("the number of images for the session is:", camera_count)
    if (camera_wide_exposure := read_camera_wide_exposure()):
        print("the wide exposure is:", camera_wide_exposure)
    if (camera_wide_gain := read_camera_wide_gain()):
        print("the wide gain is:", camera_wide_gain)


def option_C20():
    """Input Camera Data to Config (unchanged from V2) - prompts for each
    value, validates it, and saves to config.ini. Does not touch the
    device - use C22 afterwards to push these values to the Dwarf."""
    print("=== Input camera data into config.ini ===")
    data_config = dwarf_python_api.get_config_data.get_config_data()
    dwarf_id = data_config['dwarf_id']
    dwarf_id_str = dwarf_python_api.get_config_data.config_to_dwarf_id_str(dwarf_id)
    print(f"Connected to Dwarf {dwarf_python_api.get_config_data.config_to_dwarf_id_int(dwarf_id)}")

    max_exp = 15 if dwarf_id_str == "2" else 60
    camera_exposure_init = read_camera_exposure()
    prompt = f"Exposure in seconds (0 = auto - {max_exp}), fraction ok (e.g. 1/10)"
    camera_exposure = input(f"{prompt} [{camera_exposure_init or 1}]: ").strip()
    if not camera_exposure:
        camera_exposure = camera_exposure_init or "1"
    elif not validate_input(camera_exposure, 0, max_exp):
        print("Input Data Error:", camera_exposure, "- using default 1")
        camera_exposure = "1"

    camera_gain_init = read_camera_gain()
    camera_gain = input(f"Gain (0-240) [{camera_gain_init or 80}]: ").strip()
    if not camera_gain:
        camera_gain = camera_gain_init or "80"
    elif not (0 <= int(camera_gain) <= 240):
        print("Input Data Error:", camera_gain, "- using default 80")
        camera_gain = "80"

    camera_IR_init = read_camera_IR()
    if dwarf_id_str == "2":
        prompt = "IR value: 0=IRCut, 1=IRPass"
        valid_ir = ("0", "1")
    elif dwarf_id_str == "5":
        prompt = "IR value: 0=DARK, 1=Astro, 2=Duo-Band"
        valid_ir = ("0", "1", "2")
    else:
        prompt = "IR value: 0=VIS, 1=Astro, 2=Duo-Band"
        valid_ir = ("0", "1", "2")
    camera_IR = input(f"{prompt} [{camera_IR_init or 0}]: ").strip()
    if not camera_IR:
        camera_IR = camera_IR_init or "0"
    elif camera_IR not in valid_ir:
        print("Input Data Error:", camera_IR, "- using default 0")
        camera_IR = "0"

    camera_binning_init = read_camera_binning()
    prompt = "Binning value: 0=4k, 1=2k"
    valid_binning = ("0", "1")
    camera_binning = input(f"{prompt} [{camera_binning_init or 0}]: ").strip()
    if not camera_binning:
        camera_binning = camera_binning_init or "0"
    elif camera_binning not in valid_binning:
        print("Input Data Error:", camera_binning, "- using default 0")
        camera_binning = "0"

    camera_format_init = read_camera_format()
    prompt = "Format value: 2=FITS, 3=TIFF"
    valid_format = ("2", "3")
    camera_format = input(f"{prompt} [{camera_format_init or 2}]: ").strip()
    if not camera_format:
        camera_format = camera_format_init or "2"
    elif camera_format not in valid_format:
        print("Input Data Error:", camera_format, "- using default 2")
        camera_format = "2"

    camera_count_init = read_camera_count()
    camera_count = input(f"Number of images (1-999) [{camera_count_init or 999}]: ").strip()
    if not camera_count:
        camera_count = camera_count_init or "999"
    elif not (1 <= int(camera_count) <= 999):
        print("Input Data Error:", camera_count, "- using default 999")
        camera_count = "999"

    max_wide_exp = 60 if dwarf_id_str == "3" else 1
    camera_wide_exposure_init = read_camera_wide_exposure()
    camera_wide_exposure = input(f"Wide exposure in seconds (0 = auto - {max_wide_exp}), fraction ok [{camera_wide_exposure_init or 1}]: ").strip()
    if not camera_wide_exposure:
        camera_wide_exposure = camera_wide_exposure_init or "1"
    elif not validate_input(camera_wide_exposure, 0, max_wide_exp):
        print("Input Data Error:", camera_wide_exposure, "- using default 1")
        camera_wide_exposure = "1"

    if dwarf_id_str == "3":
        wg_min, wg_max, wg_default = 0, 240, "0"
    else:
        wg_min, wg_max, wg_default = 60, 160, "60"
    camera_wide_gain_init = read_camera_wide_gain()
    camera_wide_gain = input(f"Wide gain ({wg_min}-{wg_max}) [{camera_wide_gain_init or wg_default}]: ").strip()
    if not camera_wide_gain:
        camera_wide_gain = camera_wide_gain_init or wg_default
    elif not (wg_min <= int(camera_wide_gain) <= wg_max):
        print("Input Data Error:", camera_wide_gain, "- using default", wg_default)
        camera_wide_gain = wg_default

    update_cameraconfig(camera_exposure, camera_gain, camera_IR, camera_binning,
                         camera_format, camera_count, camera_wide_exposure, camera_wide_gain)
    print("Saved to config.ini.")


def option_C21():
    """Read Current Dwarf Camera Data (live) - V3: uses the live HTTP API
    (confirmed reliable for exposure/gain/IR filter) instead of the V2
    GET_ALL_PARAMS commands, which don't respond on V3 hardware."""
    mode_id = input("modeId to query (1=Normal, 2=DSO, default 1): ").strip() or "1"
    print("=== Read current Dwarf camera data (live) ===")
    data_config = dwarf_python_api.get_config_data.get_config_data()
    dwarf_id = data_config['dwarf_id']
    dwarf_id_str = dwarf_python_api.get_config_data.config_to_dwarf_id_str(dwarf_id)
    print(f"Connected to Dwarf {dwarf_python_api.get_config_data.config_to_dwarf_id_int(dwarf_id)}")
    print("------------------")

    http_result = perform_read_camera_params_http_v3(int(mode_id))
    if isinstance(http_result, dict) and http_result.get("cameras", {}).get(0):
        tele_cam = http_result["cameras"][0]
        exposure_info = tele_cam.get("exposure")
        if exposure_info:
            auto_mode = exposure_info.get("mode")
            print(f"The exposure mode is: {'Manual' if auto_mode else 'Auto'}")
            print("the exposure is:", exposure_info.get("name") or exposure_info.get("value"))
        else:
            print("the exposure has not been found")

        gain_info = tele_cam.get("gain")
        if gain_info:
            print("the gain is:", gain_info.get("value"))
        else:
            print("the gain has not been found")

        if "filterType" in tele_cam:
            camera_IR = str(tele_cam["filterType"])
            if dwarf_id_str == "2":
                print("the IR value is:", "IRCut" if camera_IR == "0" else "IRPass")
            elif dwarf_id_str == "5":
                print("the IR value is:", "DARK" if camera_IR == "0" else "ASTRO" if camera_IR == "1" else "DUAL-BAND")
            else:
                print("the IR value is:", {"0": "VIS", "1": "ASTRO"}.get(camera_IR, "DUAL-BAND"))
        else:
            print("the IRfilter has not been found")
    else:
        print("the exposure has not been found")
        print("the gain has not been found")
        print("the IRfilter has not been found")

    # stackFormat/displaySource/stackBinning live under the virtual "15"
    # tech_settings entry - astro-mode specific, so this will typically
    # print nothing here (mode_id=1, Normal/Photo). Field-confirmed
    # mapping (Aug 2026): stackFormat 2=FITS/3=TIFF, displaySource
    # 0=Single (1 not yet observed). stackBinning mapping (0=4k/1=2k) is
    # an assumption by analogy with the old tele/wide binning values -
    # not yet confirmed.
    if isinstance(http_result, dict):
        stack_settings = http_result.get("tech_settings", {}).get(15)
        if stack_settings:
            if "stackFormat" in stack_settings:
                format_map = {2: "FITS", 3: "TIFF"}
                value = stack_settings["stackFormat"]
                print("the image format value is:", format_map.get(value, value))
            if "displaySource" in stack_settings:
                display_map = {0: "Single"}  # 1 not yet observed
                value = stack_settings["displaySource"]
                print("the display source value is:", display_map.get(value, value))
            if "stackBinning" in stack_settings:
                binning_map = {0: "4k", 1: "2k"} 
                value = stack_settings["stackBinning"]
                print("the Binning value is:", binning_map.get(value, value))
        count_tele_settings = http_result.get("tech_settings", {}).get(0)
        if count_tele_settings:
            if "stackCount" in count_tele_settings:
                value = count_tele_settings["stackCount"]
                print("the tele stack count value is:", value)
            if "mosaicCount" in count_tele_settings:
                value = count_tele_settings["mosaicCount"]
                print("the mosaic stack count value is:", value)
    # Wide
    if isinstance(http_result, dict) and http_result.get("cameras", {}).get(1):
        wide_cam = http_result["cameras"][1]
        exposure_info = wide_cam.get("exposure")
        if exposure_info:
            print("the wide exposure is:", exposure_info.get("name") or exposure_info.get("value"))
        else:
            print("the wide exposure has not been found")

        gain_info = wide_cam.get("gain")
        if gain_info:
            print("the wide gain is:", gain_info.get("value"))
        else:
            print("the wide gain has not been found")
    else:
        print("the wide exposure has not been found")
        print("the wide gain has not been found")

    if isinstance(http_result, dict):
        count_wide_settings = http_result.get("tech_settings", {}).get(1)
        if count_wide_settings:
            if "stackCount" in count_wide_settings:
                value = count_wide_settings["stackCount"]
                print("the wide stack count value is:", value)

def option_C22():
    """Import Saved Config Camera Data into Dwarf - V3: exposure/gain/IR
    (tele and wide), binning, format, and count all go through their
    confirmed V3 functions.
    NOTE: binning/format/count are astro-specific settings (require the
    device to be in Astro/DSO mode - see A13/perform_enter_astro_mode() -
    or they'll fail with WS_PARSE_PROTOBUF_ERROR)."""
    print("=== Import saved config camera data into the Dwarf ===")
    data_config = dwarf_python_api.get_config_data.get_config_data()
    dwarf_id = data_config['dwarf_id']
    dwarf_id_str = dwarf_python_api.get_config_data.config_to_dwarf_id_str(dwarf_id)
    print(f"Connected to Dwarf {dwarf_python_api.get_config_data.config_to_dwarf_id_int(dwarf_id)}")

    if (camera_exposure := read_camera_exposure()):
        print("the exposure is:", camera_exposure)
        perform_set_exposure_by_name_v3(camera_exposure, dwarf_id=dwarf_id_str, camera="tele")

    if (camera_gain := read_camera_gain()):
        print("the gain is:", camera_gain)
        perform_set_gain_by_camera_v3(int(camera_gain), dwarf_id=dwarf_id_str, camera="tele")

    if (camera_IR := read_camera_IR()):
        print("the IR value is:", camera_IR)
        # Modern mechanism (confirmed Sep 2026 on D2/D3/Mini alike -
        # see option_C9's own comment / protocol-learnings.md).
        perform_set_astro_ir_filter_v3(int(camera_IR))

    if (camera_binning := read_camera_binning()):
        print("the Binning value is:", camera_binning)
        perform_set_astro_stack_binning_v3(int(camera_binning))

    if (camera_format := read_camera_format()):
        print("the image format value is:", camera_format)
        perform_set_astro_stack_format_v3(int(camera_format))

    if (camera_count := read_camera_count()):
        print("the number of images for the session is:", camera_count)
        perform_set_astro_stack_count_v3(int(camera_count), camera="tele")

    if (camera_wide_exposure := read_camera_wide_exposure()):
        print("the wide exposure is:", camera_wide_exposure)
        perform_set_exposure_by_name_v3(camera_wide_exposure, dwarf_id=dwarf_id_str, camera="wide")

    if (camera_wide_gain := read_camera_wide_gain()):
        print("the wide gain is:", camera_wide_gain)
        perform_set_gain_by_camera_v3(int(camera_wide_gain), dwarf_id=dwarf_id_str, camera="wide")


def choice_camera():
    while True:
        display_menu_camera()
        choice = get_user_choice_camera().upper()
        actions = {
            'C1': option_C1, 'C2': option_C2, 'C3': option_C3, 'C4': option_C4,
            'C5': option_C5, 'C6': option_C6, 'C7': option_C7, 'C8': option_C8,
            'C9': option_C9, 'C10': option_C10, 'C11': option_C11, 'C12': option_C12,
            'C13': option_C13, 'C14': option_C14, 'C15': option_C15, 'C16': option_C16,
            'C17': option_C17, 'C18': option_C18,
            'C19': option_C19, 'C20': option_C20, 'C21': option_C21, 'C22': option_C22,
        }
        if choice == '0':
            print("Return to the main menu")
            break
        elif choice in actions:
            actions[choice]()
        else:
            print("Invalid choice. Please enter a correct value.")


# ---------------------------------------------------------------------------
# Astro sub-menu
# ---------------------------------------------------------------------------

def display_menu_astro():
    print("")
    print("------------------ ASTRO ------------------")
    print("A0.  Set observer location (longitude/latitude/timezone)")
    print("A1.  Set astro exposure (by name, e.g. 0.5, 180)")
    print("A2.  Set astro gain (raw displayed value, 40-240 for tele)")
    print("A3.  Set stackCount/mosaicCount (subframes to stack)")
    print("A4.  Start/Stop platform calibration")
    print("A5.  Start/Stop autofocus (normal or infinite)")
    print("A6.  Start/Stop EQ solving (polar alignment)")
    print("A7.  GOTO a target (RA/Dec or solar system object)")
    print("A8.  Stop GOTO")
    print("A9.  Start/Stop astro stacking session")
    print("A10. Read stacking status (progress)")
    print("A11. Wait until End of Imaging Session")
    print("A12. Finish/Finalize session (Go Live) - do this before starting a new one")
    print("A13. Enter astro shooting mode (DSO=2, Sun=8, Moon=9, Planet=10...)")
    print("A14. Enter Solar mode (Sun/Moon/Planet shortcut, default Sun)")
    print("A15. Set binning/file format")
    print("A16. Set Mosaic Framing")
    print("A17. Start Mosaic Session")
    print("A18. Megastack: stack several sessions together on the Dwarf (check, start, follow)")
    print("0.   Return")


def get_user_choice_astro():
    try:
        return input("Enter your choice (A0 to A18) or 0 to return: ")
    except KeyboardInterrupt:
        print("Operation interrupted by the user (CTRL+C).")
        return '0'


def option_A0():
    print("=== Set observer location ===")
    input_test()


def option_A1():
    print("=== Set astro exposure ===")
    camera_choice = input("Camera: tele/wide (default tele): ").strip() or "tele"
    dwarf_id = dwarf_python_api.get_config_data.get_config_data().get('dwarf_id')
    dwarf_id_str = dwarf_python_api.get_config_data.config_to_dwarf_id_str(dwarf_id) or "2"
    name = input("Exposure name (e.g. 0.5, 180, 1/1000): ").strip()
    if name and validate_exposure_name(name, dwarf_id_str, camera_choice):
        perform_set_astro_exposure_by_name_v3(name, dwarf_id=dwarf_id_str, camera=camera_choice)


def option_A2():
    print("=== Set astro gain ===")
    camera_choice = input("Camera: tele/wide (default tele): ").strip() or "tele"
    dwarf_id = dwarf_python_api.get_config_data.get_config_data().get('dwarf_id')
    dwarf_id_str = dwarf_python_api.get_config_data.config_to_dwarf_id_str(dwarf_id) or "2"
    value = input("Gain value (displayed number, 40-240 for tele): ").strip()
    if value and value.lstrip('-').isdigit() and validate_gain_value(int(value), mode=2, dwarf_id=dwarf_id_str, camera=camera_choice):
        perform_set_astro_gain_v3(int(value), camera=camera_choice)
    elif value:
        print(f"Invalid gain value '{value}': must be a whole number.")


def option_A3():
    print("=== stackCount / mosaicCount ===")
    camera_choice = input("Camera: tele/wide (default tele): ").strip() or "tele"
    stack = input("Number of subframes to stack (1-999, blank = skip): ").strip()
    mosaic = input("Number of subframes per panels (1-249, blank = skip, tele only): ").strip()
    if stack:
        perform_set_astro_stack_count_v3(int(stack), camera=camera_choice)
    if mosaic:
        perform_set_astro_mosaic_count_v3(int(mosaic))


def option_A4():
    print("=== Platform calibration ===")
    choice = input("S(tart) / T(op, i.e. stop)? ").strip().upper()
    if choice == 'S':
        perform_calibration()
    elif choice == 'T':
        perform_stop_calibration()


def option_A5():
    print("=== Autofocus ===")
    choice = input("S(tart) / T(op, i.e. stop)? ").strip().upper()
    if choice == 'S':
        infinite = input("Infinite focus? (y/N): ").strip().lower() == 'y'
        perform_start_autofocus(infinite=infinite)
    elif choice == 'T':
        perform_stop_autofocus()


def option_A6():
    print("=== EQ solving (polar alignment) ===")
    choice = input("S(tart) / T(op, i.e. stop)? ").strip().upper()
    if choice == 'S':
        result = start_polar_align()
        print(f"Result: {result}")
    elif choice == 'T':
        stop_polar_align()


def option_A7():
    print("=== GOTO ===")
    print("1) RA/Dec target   2) Solar system object   3) Quick target (Polaris/Vega/M42/M31/Jupiter)")
    choice = input("Choice: ").strip()
    if choice == '1':
        ra = input("RA (decimal hours): ").strip()
        dec = input("Dec (decimal degrees): ").strip()
        target = input("Target name: ").strip()
        if ra and dec:
            perform_goto(float(ra), float(dec), target)
    elif choice == '2':
        target_name = input("Target (Sun/Moon/planet): ").strip()
        select_solar_target(target_name)
    elif choice == '3':
        perform_goto_quick_target()


# Fixed RA (decimal hours)/Dec (decimal degrees) for quick manual testing -
# ported from the original V2 test app (dwarf_test_apiV2/main.py).
QUICK_TARGETS = {
    "polaris": (2.5390302777777776, 89.26980527777778),
    "vega": (18.61522686111111, 38.784415833333334),
    "m42": (5.588475138888889, -5.3923),
    "m31": (0.7122101388888887, 41.271721388888885),
}


def perform_goto_quick_target():
    print("Quick targets: Polaris, Vega, M42, M31, Jupiter")
    name = input("Target: ").strip()
    key = name.lower()
    if key == "jupiter":
        select_solar_target("Jupiter")
        return
    if key in QUICK_TARGETS:
        ra, dec = QUICK_TARGETS[key]
        perform_goto(ra, dec, name)
        return
    print(f"Unknown quick target '{name}' - use option 1 (RA/Dec) or 2 (solar system) instead.")


def select_solar_target (target):
   
    target_name = target
    target_id = None
   
    if (target.lower() == "mercury"):
        target_id = 1

    if (target.lower() == "venus"):
        target_id = 2

    if (target.lower() == "mars"):
        target_id = 3

    if (target.lower() == "jupiter"):
        target_id = 4

    if (target.lower() == "saturn"):
        target_id = 5

    if (target.lower() == "uranus"):
        target_id = 6

    if (target.lower() == "neptune"):
        target_id = 7

    if (target.lower() == "moon"):
        target_id = 8

    if (target.lower() == "sun"):
        target_id = 9

    if target_id in (8, 9):
        # Confirmed on real hardware: for the Sun and Moon specifically,
        # CMD_ASTRO_START_GOTO_SOLAR_SYSTEM (11003) itself performs a
        # visual check against the camera feed - not just a mathematical
        # (ephemeris-based) pointing like the other solar system targets.
        # It fails with CODE_ASTRO_SUN_MOON_NOT_FOUND (-11531) if the lens
        # cap is on or the target isn't actually visible near the computed
        # position. See MIGRATION_V3.md.
        print("REMINDER: for Sun/Moon, remove the lens cap and make sure")
        print("the target is roughly visible/unobstructed - the GOTO itself")
        print("performs a visual check and will fail with")
        print("CODE_ASTRO_SUN_MOON_NOT_FOUND otherwise.")

    if target_id:
        perform_goto_stellar(target_id, target_name)
    else:
        print("Warning: Target not found!")

def option_A8():
    print("=== Stop GOTO ===")
    perform_stop_goto()


def option_A9():
    print("=== Astro stacking session ===")
    print("REMINDER: the firmware rejects this with CODE_ASTRO_NEED_GOTO")
    print("(-11513) unless a GOTO (A7) has actually been performed first -")
    print("confirmed on real hardware. Entering astro mode (A1-A3 settings)")
    print("alone is NOT enough, you need a real target set via GOTO.")
    camera_choice = input("Camera: tele/wide (default tele): ").strip() or "tele"
    choice = input("S(tart) / T(op, i.e. stop)? ").strip().upper()
    if choice == 'S':
        if camera_choice == "wide":
            perform_takeAstroWidePhoto()
        else:
            perform_takeAstroPhoto()
    elif choice == 'T':
        if camera_choice == "wide":
            perform_stopAstroWidePhoto()
        else:
            perform_stopAstroPhoto()
        print("")
        print("REMINDER: once a session is done/stopped, the official app")
        print("shows a 'Finish/Edit' screen - A12 (Go Live) is the API")
        print("equivalent of pressing 'Finish'. Skipping it and starting a")
        print("new session directly gets rejected with")
        print("CODE_ASTRO_FUNCTION_BUSY. Run A12 before starting a new one.")


def option_A10():
    print("=== Stacking status ===")
    status = perform_read_astro_stacking_status_v3()
    if status is None:
        print("Not connected.")
    else:
        print(json.dumps(status, indent=2, default=str))


def option_A11():
    print("=== Wait until End of Imaging Session ===")
    camera_choice = input("Camera: tele/wide (default tele): ").strip() or "tele"
    if camera_choice == "wide":
        perform_waitEndAstroWidePhoto()
    else:
        perform_waitEndAstroPhoto()

def option_A12():
    print("=== Finish/Finalize session (Go Live) ===")
    print("This is the API equivalent of pressing 'Finish' on the official")
    print("app's end-of-session screen (Finish/Edit). Confirmed necessary:")
    print("skipping this and starting a new stacking session directly")
    print("gets rejected with CODE_ASTRO_FUNCTION_BUSY.")
    perform_GoLive()


def option_A13():
    print("=== Enter astro shooting mode ===")
    print("Modes (from the firmware's shooting_mode_and_techs table):")
    print("  2  = DSO (Deep Sky Object) - galaxies, nebulae, clusters")
    print("  3  = Sun/Moon (parent mode)")
    print("  4  = Milky Way")
    print("  5  = Star Trail")
    print("  8  = Sun")
    print("  9  = Moon")
    print("  10 = Planet")
    print("NOTE: perform_enter_astro_mode() (used elsewhere, e.g. option C2)")
    print("is hardcoded to mode=8 (Sun) - use THIS option for DSO (mode=2)")
    print("or any other astro mode.")
    mode = input("Mode (default 2 for DSO): ").strip() or "2"
    tech = input("Tech (default 2, present in all astro modes): ").strip() or "2"
    perform_enter_shooting_mode(int(mode), int(tech))


def option_A14():
    print("=== Enter Solar mode (Sun/Moon/Planet) ===")
    print("Modes (from the firmware's shooting_mode_and_techs table):")
    print("  8  = Sun (confirmed working on real hardware)")
    print("  9  = Moon")
    print("  10 = Planet")
    print("  3  = Sun/Moon (parent mode)")
    mode = input("Mode (default 8 for Sun): ").strip() or "8"
    tech = input("Tech (default 2, present in all astro modes): ").strip() or "2"
    perform_enter_shooting_mode(int(mode), int(tech))

def option_A15():
    print("=== binning / format ===")
    binning = input("binning (0:4k, 1:2k, blank = skip): ").strip()
    file_format = input("file format (2:FITS, 3:TIFF, blank = skip): ").strip()
    if binning in ("0", "1"):
        perform_set_astro_stack_binning_v3(int(binning))
    if file_format in ("2", "3"):
        perform_set_astro_stack_format_v3(int(file_format))

framingX = 100
framingY = 100
def get_framing(prompt):
    value = input(prompt).strip()

    try:
        value = int(value)
        if 100 <= value <= 180 and value % 10 == 0:
            return value
    except ValueError:
        pass

    return 100


def option_A16():
    print("=== Mosaic Framing X/Y ===")
    global framingX, framingY

    framingX = get_framing("Mosaic Framing X : (100 to 180, blank = 100 1X): ")
    framingY = get_framing("Mosaic Framing Y : (100 to 180, blank = 100 1X): ")
    

def option_A17():
    if framingX == 100 and framingY == 100:
        print ("Warning; the framing is set at default, you can't do Mosaic session")
        return
        
    print("=== Start Mosaic Session ===")
    print("=== First You need to choose the Mosaic Framing and the Mosaic Stack Count ===")
    print("=== Then You need to choose a target  ===")
    print("=== Then Starting the GOTO  ===")
    print(f"=== The current Framing is {framingX} x {framingY} ===")
    confirm = input("Ready to Start the Mosaic ? (y/N): ")
    if confirm.lower() == 'y':
        perform_start_mosaic_v3(framingX, framingY)


def option_A18():
    """Megastack (CMD_ASTRO_CHECK_IF_RESTACKABLE then CMD_ASTRO_START_RESTACK,
    like the official app): the session folders as on the Dwarf's disk."""
    print("=== Megastack ===")
    root = input("Astronomy folder on the Dwarf (default /DWARF_mini/Astronomy): ").strip() or "/DWARF_mini/Astronomy"
    print("Session folder names, one per line (e.g. DWARF_RAW_TELE_LDN 1235_EXP_120_GAIN_80_2026-10-17-22-05-06-912),")
    print("an empty line to finish:")
    names = []
    while True:
        name = input("> ").strip().strip("/")
        if not name:
            break
        names.append(name if name.startswith("/") else f"{root.rstrip('/')}/{name}")
    if len(names) < 2:
        print("At least 2 sessions.")
        return
    check = perform_check_restackable(names)
    print(f"Check: {check}")
    if not check or not check["ok"]:
        return
    if input("Start the megastack? (y/N): ").strip().lower() != "y":
        return
    start = perform_start_restack(names)
    print(f"Start: {start}")
    if not start or not start["ok"]:
        return
    print("Following the task (CTRL+C to stop following - the Dwarf goes on):")
    last = None
    try:
        while True:
            state = get_task_state()
            if state != last:
                print(f"  {time.strftime('%H:%M:%S')} {state}")
                last = state
            if state and state["state"] in ("OPERATION_STATE_STOPPED", "OPERATION_STATE_IDLE"):
                break
            time.sleep(5)
    except KeyboardInterrupt:
        pass


def choice_astro():
    while True:
        display_menu_astro()
        choice = get_user_choice_astro().upper()
        actions = {
            'A0': option_A0,
            'A1': option_A1, 'A2': option_A2, 'A3': option_A3, 'A4': option_A4,
            'A5': option_A5, 'A6': option_A6, 'A7': option_A7, 'A8': option_A8,
            'A9': option_A9, 'A10': option_A10, 'A11': option_A11, 'A12': option_A12,
            'A13': option_A13, 'A14': option_A14, 'A15': option_A15, 'A16': option_A16,
            'A17': option_A17, 'A18': option_A18
        }
        if choice == '0':
            print("Return to the main menu")
            break
        elif choice in actions:
            actions[choice]()
        else:
            print("Invalid choice. Please enter a correct value.")


# ---------------------------------------------------------------------------
# Motor (joystick) sub-menu
# ---------------------------------------------------------------------------

def display_menu_motor():
    print("")
    print("------------------ MOTOR ------------------")
    print("M1. One-off movement (angle + amplitude)")
    print("M2. Stop the movement")
    print("C. Closed Barrel Position")
    print("C2. Closed Barrel Position for D2")
    print("I. Init Horizontal Position")
    print("I3. Init Horizontal Position for D3")
    print("P. Polar Align Position")
    print("P3. Polar Align Position For D3")
    print("PM. Polar Align Position For Mini")
    print("S. Turn 90° for Second Polar Align Position")
    print("S3. Turn 90° for Second Polar Align Position for D3")
    print("RR. Option RR. Reset Rotation Axis (not for the Mini)")
    print("RS. Option RS. Reset Pitch Axis")
    print("GP. Option GP. Read Position (D3 only)")
    print("SP. Option SP. Save the Position (axes reset first; Pitch, + Rotation on D2/D3)")
    print("GO. Option GO. Go to the saved Position (axes reset first)")
    print("PA. Option PA. Auto Polar align")
    print("PS. Option PS. Stop Polar align")
    print("0.  Return")


def get_user_choice_motor():
    try:
        return input("Enter your choice (M1,M2,C,C2,I,P,P3,PM,S,SP,GO or 0 to return to main menu: ")
    except KeyboardInterrupt:
        print("Operation interrupted by the user (CTRL+C).")
        return '0'


def option_M1():
    print("=== One-off movement ===")
    print("(synchronous control - fine for a small adjustment, not for a")
    print(" continuous drag like in the app - see MIGRATION_V3.md)")
    angle = input("Angle in degrees (0-360): ").strip()
    length = input("Amplitude (roughly 0.01 to 1): ").strip()
    if angle and length:
        perform_motor_joystick_v3(float(angle), float(length))


def option_M2():
    print("=== Stop movement ===")
    perform_motor_joystick_stop_v3()

def option_MC():
    print("You selected Option C. Closed Barrel Position")
    print("")
    # Add your Option MC functionality here
    motor_action(1)

def option_MC2():
    print("You selected Option C2. Closed Barrel Position for D2")
    print("")
    # Add your Option MC2 functionality here
    motor_action(12)


def option_MI():
    print("You selected Option I. Init Horizontal Position")
    print("")
    # Add your Option MI functionality here
    motor_action(2)

def option_MI3():
    print("You selected Option I. Init Horizontal Position for D3")
    print("")
    # Add your Option MI functionality here
    motor_action(9)

def option_MP():
    print("You selected Option P. Polar Align Position")
    print("")
    # Add your Option MP functionality here
    motor_action(3)

def option_MP3():
    print("You selected Option P. Polar Align Position for D3")
    print("")
    # Add your Option MP functionality here
    motor_action(7)

def option_MPM():
    print("You selected Option P. Polar Align Position for Mini")
    print("")
    # Add your Option MP functionality here
    motor_action(11)

def option_MS():
    print("You selected Option S. Turn 90° for Second Polar Align Position")
    print("")
    # Add your Option MS functionality here
    motor_action(4)

def option_MS3():
    print("You selected Option S. Turn 90° for Second Polar Align Position for D3")
    print("")
    # Add your Option MS functionality here
    motor_action(4,0.5)

def option_RR():
    print("You selected Option RR. Reset Rotation Axis")
    print("")
    # Add your Option RR functionality here
    motor_action(5)

def option_RS():
    print("You selected Option RS.  Reset Pitch Axis")
    print("")
    # Add your Option RS functionality here
    motor_action(6)

def option_GP():
    print("You selected Option GP.  Read Position")
    print("")
    # Add your Option GP functionality here
    motor_action(8)

SAVED_POSITION_FILE = "saved_position.json"

def _is_mini():
    """The Mini's Rotation axis has no home switch: it can't be reset, so
    only its Pitch is saved / restored."""
    dwarf_id = dwarf_python_api.get_config_data.get_config_data().get('dwarf_id')
    return dwarf_python_api.get_config_data.config_to_dwarf_id_int(dwarf_id) == 5

def option_SP():
    print("You selected Option SP.  Save the Position (Pitch, and Rotation on D2 / D3)")
    print("")
    # The opening position, to come back to after the lenses were closed
    # (Astro Dwarf Session's end of the night). The Dwarf gives a motor
    # position only once that axis was reset since it was switched on
    # (NEED RESET): reset first - the axis goes to its limit and comes back
    # to where it was (user-confirmed), so the position read is the one
    # the user placed it at. The Mini's Rotation can't be reset.
    mini = _is_mini()
    if not mini and not motor_action(5):
        print("Rotation reset failed.")
        return
    if not motor_action(6):
        print("Pitch reset failed.")
        return
    pitch = perform_get_motor_position_full(2)
    if pitch is None:
        print("Pitch position not read.")
        return
    saved = {"pitch": round(float(pitch), 2), "saved_at": time.strftime("%Y-%m-%d %H:%M")}
    if not mini:
        rotation = perform_get_motor_position_full(1)
        if rotation is None:
            print("Rotation position not read.")
            return
        saved["rotation"] = round(float(rotation), 2)
    with open(SAVED_POSITION_FILE, "w", encoding="utf-8") as f:
        json.dump(saved, f)
    print(f"Position saved: {saved} ({SAVED_POSITION_FILE})")

def option_GO():
    print("You selected Option GO.  Go to the saved Position")
    print("")
    try:
        with open(SAVED_POSITION_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        pitch = float(saved["pitch"])
        rotation = saved.get("rotation")
    except (OSError, ValueError, KeyError, TypeError):
        print(f"No saved position ({SAVED_POSITION_FILE}): use SP first.")
        return
    # Reset first: the reference may be lost (Dwarf powered off and on).
    # Same order as the polar position: Rotation reset, Pitch reset,
    # Rotation, then Pitch.
    with_rotation = rotation is not None and not _is_mini()
    if with_rotation and not motor_action(5):
        print("Rotation reset failed.")
        return
    if not motor_action(6):
        print("Pitch reset failed.")
        return
    if with_rotation:
        ok = perform_motor_run_to_v3(1, float(rotation), speed=10)
        print(f"Go to Rotation {float(rotation):.2f}: {'done' if ok else 'failed'}")
        if not ok:
            return
    ok = perform_motor_run_to_v3(2, pitch, speed=10)
    print(f"Go to Pitch {pitch:.2f}: {'done' if ok else 'failed'}")
    for motor_id, name in ((1, "Rotation"), (2, "Pitch")):
        if motor_id == 1 and not with_rotation:
            continue
        read = perform_get_motor_position_full(motor_id)
        if read is not None:
            print(f"{name} position now: {read:.2f}")

def option_PA():
    print("You selected Option PA.  Auto Polar align")
    print("")
    # Add your Option GP functionality here
    start_polar_align()

def option_PS():
    print("You selected Option PS.  Stop Polar align")
    print("")
    # Add your Option GP functionality here
    stop_polar_align()

def choice_test():
    while True:
        display_menu_test()
        user_choice = get_user_choice_test().upper()

        if user_choice == 'T1':
            option_20()

        elif user_choice == 'T2':
            option_21()

        elif user_choice == 'T3':
            option_22()

        elif user_choice == 'T4':
            option_23()

        elif user_choice == 'D':
            if (option_24() == '0'):
              break

        elif user_choice == 'S':
            if (option_25() == '0'):
              break

        elif user_choice == 'SM':
            if (option_26() == '0'):
              break

        elif user_choice == '0':
            print("Return to the main menu")
            break

        else:
            print("Invalid choice. Please enter a correct value.")


# ---------------------------------------------------------------------------
# LED/RGB light sub-menu (MODULE_RGB_POWER, module 5)
# ---------------------------------------------------------------------------

def display_menu_lights():
    print("")
    print("------------------ LIGHTS ------------------")
    print("L1. Turn RGB lights ON")
    print("L2. Turn RGB lights OFF")
    print("L3. Turn power indicator light ON")
    print("L4. Turn power indicator light OFF")
    print("0.  Return")


def get_user_choice_lights():
    try:
        return input("Enter your choice (L1 to L4) or 0 to return: ")
    except KeyboardInterrupt:
        print("Operation interrupted by the user (CTRL+C).")
        return '0'


def option_L1():
    print("=== RGB lights ON ===")
    perform_powerOpenRGB()


def option_L2():
    print("=== RGB lights OFF ===")
    perform_powerCloseRGB()


def option_L3():
    print("=== Power indicator light ON ===")
    perform_powerIndOn()


def option_L4():
    print("=== Power indicator light OFF ===")
    perform_powerIndOff()


def choice_lights():
    while True:
        display_menu_lights()
        choice = get_user_choice_lights().upper()
        actions = {'L1': option_L1, 'L2': option_L2, 'L3': option_L3, 'L4': option_L4}
        if choice == '0':
            print("Return to the main menu")
            break
        elif choice in actions:
            actions[choice]()
        else:
            print("Invalid choice. Please enter a correct value.")


# ---------------------------------------------------------------------------
# Panorama sub-menu (MODULE_PANORAMA, module 10) - sequences confirmed by
# PCAPdroid captures of the official app (30 Sep / 2 Oct 2026), see the
# Panorama section of dwarf_utils.py. Both kinds run in panorama mode
# (shooting mode 7 / tech 6): N1 first, or use N3 / N7 which include it.
# ---------------------------------------------------------------------------

def display_menu_panorama():
    print("")
    print("----------------- PANORAMA -----------------")
    print("N1. Enter panorama mode (mode 7 / tech 6)")
    print("    -- Classic panorama (grid) --")
    print("N2. Set grid (rows x cols)")
    print("N3. Full classic panorama: mode + grid + start")
    print("NE. Start by euler range (yaw / pitch degrees, old API)")
    print("    -- New panorama (manual framing on the wide view) --")
    print("N4. Open framing")
    print("N5. Set framing rect (size in degrees, centre)")
    print("N6. Validate framing and start")
    print("N7. Full framed panorama: mode + framing + rect + start")
    print("NV. Save last framing preview (WebP)")
    print("    -- Both --")
    print("N8. Follow progress until the end (CTRL+C to stop following)")
    print("N9. Show panorama state")
    print("NS. Stop panorama")
    print("0.  Return")


def get_user_choice_panorama():
    try:
        return input("Enter your choice (N1 to N9, NE, NV, NS) or 0 to return: ")
    except KeyboardInterrupt:
        print("Operation interrupted by the user (CTRL+C).")
        return '0'


def _ask_number(prompt, default, cast=float):
    """Input with a default value; returns None on invalid input."""
    raw = input(f"{prompt} [{default}]: ").strip()
    try:
        return cast(raw) if raw else default
    except ValueError:
        print(f"Invalid number: {raw!r}")
        return None


def _ask_grid():
    rows = _ask_number("Rows", 2, int)
    cols = _ask_number("Columns", 3, int) if rows is not None else None
    if rows is None or cols is None or rows < 1 or cols < 1:
        print("Rows and columns must be integers >= 1.")
        return None
    return rows, cols


def _ask_rect():
    """Framing rect from a size in degrees around a centre of the wide view
    (0.5, 0.5 = centre). The wide view is ~45 x 26 degrees."""
    width = _ask_number("Width (degrees)", 10.0)
    height = _ask_number("Height (degrees)", 8.0) if width is not None else None
    cx = _ask_number("Centre X (0..1)", 0.5) if height is not None else None
    cy = _ask_number("Centre Y (0..1)", 0.5) if cx is not None else None
    if None in (width, height, cx, cy):
        return None
    rect = panorama_rect_from_degrees(cx, cy, width, height)
    print(f"Rect (x1, y1, x2, y2) = {tuple(round(v, 4) for v in rect)}")
    return rect


def _print_panorama_state(state=None):
    state = state if state is not None else perform_get_panorama_state()
    if state is None:
        print("No client / not connected.")
        return
    preview = state.get("preview_webp")
    print(f"running={state.get('running')}  images={state.get('completed')}/{state.get('total')}  "
          f"framing={state.get('framing')}  rect={state.get('rect')}  fov={state.get('fov')}  "
          f"preview={'%d bytes' % len(preview) if preview else None}")


def option_N1():
    print("=== Enter panorama mode ===")
    print("OK" if perform_enter_panorama_mode() else "Failed")


def option_N2():
    print("=== Set panorama grid ===")
    grid = _ask_grid()
    if grid:
        print("OK" if perform_set_panorama_grid_v3(*grid) else "Failed")


def option_N3():
    print("=== Full classic panorama (grid) ===")
    print("Leave rows empty to keep the grid stored on the Dwarf.")
    raw = input("Rows [keep]: ").strip()
    rows = cols = None
    if raw:
        try:
            rows = int(raw)
            cols = int(input("Columns: ").strip())
        except ValueError:
            print("Rows and columns must be integers.")
            return
    print("Started" if perform_panorama_grid(rows, cols) else "Failed")


def option_NE():
    print("=== Start panorama by euler range (old API, untested on V3) ===")
    yaw = _ask_number("Yaw range (degrees)", 30.0)
    pitch = _ask_number("Pitch range (degrees)", 10.0) if yaw is not None else None
    if yaw is not None and pitch is not None:
        print("Started" if perform_start_panorama_by_euler_range(yaw, pitch) else "Failed")


def option_N4():
    print("=== Open framing ===")
    print("OK" if perform_start_panorama_framing() else "Failed")


def option_N5():
    print("=== Set framing rect ===")
    rect = _ask_rect()
    if rect:
        print("OK" if perform_update_panorama_framing_rect(*rect) else "Failed")


def option_N6():
    print("=== Validate framing and start ===")
    print("Started" if perform_start_panorama_grid() else "Failed")


def option_N7():
    print("=== Full framed panorama ===")
    rect = _ask_rect()
    if not rect:
        return
    ok = (perform_enter_panorama_mode()
          and perform_start_panorama_framing()
          and perform_update_panorama_framing_rect(*rect))
    if ok:
        time.sleep(1)  # let the device answer with the rect echo + preview
        _print_panorama_state()
        ok = perform_start_panorama_grid()
    print("Started" if ok else "Failed")


def option_NV():
    print("=== Save framing preview ===")
    path = input("File [panorama_preview.webp]: ").strip() or "panorama_preview.webp"
    print(f"Saved to {path}" if perform_save_panorama_preview(path) else "No preview received yet (open framing / set a rect first).")


def option_N8():
    print("=== Follow panorama progress (CTRL+C to stop following) ===")
    seen_running = False
    try:
        while True:
            state = perform_get_panorama_state()
            _print_panorama_state(state)
            if state is None:
                return
            if state.get("running"):
                seen_running = True
            elif seen_running and state.get("running") is False:
                print("Panorama finished.")
                return
            time.sleep(2)
    except KeyboardInterrupt:
        print("Stopped following (the panorama keeps running - use NS to stop it).")


def option_N9():
    print("=== Panorama state ===")
    _print_panorama_state()


def option_NS():
    print("=== Stop panorama ===")
    print("OK (the current image completes first)" if perform_stop_panorama() else "Failed")


def choice_panorama():
    actions = {
        'N1': option_N1, 'N2': option_N2, 'N3': option_N3, 'NE': option_NE,
        'N4': option_N4, 'N5': option_N5, 'N6': option_N6, 'N7': option_N7,
        'NV': option_NV, 'N8': option_N8, 'N9': option_N9, 'NS': option_NS,
    }
    while True:
        display_menu_panorama()
        choice = get_user_choice_panorama().upper()
        if choice == '0':
            print("Return to the main menu")
            break
        elif choice in actions:
            actions[choice]()
        else:
            print("Invalid choice. Please enter a correct value.")


def choice_motor():
    while True:
        display_menu_motor()
        user_choice = get_user_choice_motor().upper()
        if user_choice == 'M1':
            option_M1()
        elif user_choice == 'M2':
            option_M2()

        elif user_choice == 'C':
            option_MC()

        elif user_choice == 'C2':
            option_MC2()

        elif user_choice == 'I':
            option_MI()

        elif user_choice == 'I3':
            option_MI3()

        elif user_choice == 'P':
            option_MP()

        elif user_choice == 'P3':
            option_MP3()

        elif user_choice == 'PM':
            option_MPM()

        elif user_choice == 'S':
            option_MS()

        elif user_choice == 'S3':
            option_MS3()

        elif user_choice == 'RR':
            option_RR()

        elif user_choice == 'RS':
            option_RS()

        elif user_choice == 'GP':
            option_GP()

        elif user_choice == 'SP':
            option_SP()

        elif user_choice == 'GO':
            option_GO()

        elif user_choice == 'PA':
            option_PA()

        elif user_choice == 'PS':
            option_PS()

        elif user_choice == '0':
            print("Return to the main menu")
            break

        else:
            print("Invalid choice. Please enter a correct value.")


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def main():
    while True:
        display_menu()
        choice = get_user_choice().upper()

        if choice == '1':
            option_1()
        elif choice == '2':
            option_2()
        elif choice == 'B':
            choice_bluetooth()
        elif choice == 'C':
            choice_camera()
        elif choice == 'A':
            choice_astro()
        elif choice == 'M':
            choice_motor()
        elif choice == 'L':
            choice_lights()
        elif choice == 'N':
            choice_panorama()
        elif choice == 'I':
            perform_enter_photo_mode()
            get_live_data()
        elif choice == 'S':
            option_S()
        elif choice == 'D':
            option_D()
        elif choice == 'P':
            option_P()
        elif choice == 'R':
            option_R()
        elif choice == 'T':
            option_T()
        elif choice == '0':
            print("Goodbye.")
            # IMPORTANT: perform_disconnect() must be called before exiting,
            # otherwise the background event_loop_thread (non-daemon, see
            # websockets_utils.py) keeps running forever and the Python
            # process never actually terminates, even after this loop
            # returns - confirmed on real hardware (the process kept
            # running silently after a full GOTO+stacking session, with
            # nothing left to do and no further command sent). See
            # MIGRATION_V3.md.
            perform_disconnect()
            break
        else:
            print("Invalid choice. Please enter a correct value.")


if __name__ == "__main__":
    main()