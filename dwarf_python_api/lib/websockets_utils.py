import websockets.client
import google.protobuf.message
import asyncio
import threading
import contextlib
import json
import gzip
import os
import time
import concurrent.futures
from enum import Enum

import dwarf_python_api.lib.my_logger as log
from dwarf_python_api.lib.lib_params import get_param_lib, get_override
from dwarf_python_api.lib.my_logger import  SUCCESS_LEVEL_NUM

import dwarf_python_api.proto.protocol_pb2 as protocol
import dwarf_python_api.proto.notify_pb2 as notify
import dwarf_python_api.proto.astro_pb2 as astro
import dwarf_python_api.proto.system_pb2 as system

# CMD_NOTIFY_ELE (battery %) arrives about every 64 s; the value shown is
# refreshed when it moved by 10 points or after this many seconds
BATTERY_REFRESH_S = 15 * 60
import dwarf_python_api.proto.camera_pb2 as camera
import dwarf_python_api.proto.rgb_pb2 as rgb
import dwarf_python_api.proto.motor_control_pb2 as motor
# in notify
import dwarf_python_api.proto.base_pb2 as base__pb2
# V3: module MODULE_DEVICE_CONFIG (14), astro mode / camera init handshake
import dwarf_python_api.proto.task_center_pb2 as task_center
import dwarf_python_api.proto.shooting_schedule_pb2 as shooting_schedule
# import data for config.py
import dwarf_python_api.get_config_data

# Megastack (re-stack several sessions on the Dwarf): the official app's
# command, pcap-confirmed Oct 2026 (Dwarf Mini) - the gap between
# CMD_ASTRO_STOP_MAKE_FITS_THUMB (11034) and CMD_ASTRO_STOP_RESTACKED
# (11036), not in protocol.proto. Request ReqStartRepostprocess (the same
# src_dirs as CMD_ASTRO_CHECK_IF_RESTACKABLE, sent first), response
# ResRepostprocess (result_dir); the task then reports through
# CMD_NOTIFY_EXCLUSIVE_SYSTEM_IO_TASK_STATE (TASK_ID_ASTRO_MULTI_STACK).
CMD_ASTRO_START_RESTACK = 11035

class Dwarf_Result (Enum):
    DISCONNECTED = -2;
    WARNING = -1;
    ERROR = 0;
    OK = 1;

# Global variables to keep track of the client instance and event loop
global client_instance, event_loop, event_loop_thread
client_instance = None
event_loop = None
event_loop_thread = None
gb_timeout = 150 # 240 - kept for compatibility, see set_param_lib("command_timeout")
ERROR_TIMEOUT = -5
ERROR_INTERRUPTED = -10
ERROR_SLAVEMODE = -15

# Define the static table of valid command-result pairs
VALID_PAIRS = {
    (protocol.CMD_SYSTEM_SET_MASTERLOCK, protocol.CMD_NOTIFY_WS_HOST_SLAVE_MODE),
    # V3: the end of a shot (photo/burst/video/timelapse) is now notified
    # via technique-specific commands (CMD_NOTIFY_PHOTO_STATE etc.),
    # instead of the old CMD_NOTIFY_TELE_FUNCTION_STATE/WIDE_FUNCTION_STATE
    # which no longer seems to be emitted by the V3 firmware for these
    # techniques (see MIGRATION_V3.md). We keep the old pairs for V2
    # compatibility (in case the firmware still sends them) and add the
    # new ones.
    (protocol.CMD_CAMERA_TELE_PHOTOGRAPH, protocol.CMD_NOTIFY_TELE_FUNCTION_STATE),
    (protocol.CMD_CAMERA_TELE_PHOTOGRAPH, protocol.CMD_NOTIFY_PHOTO_STATE),
    (protocol.CMD_CAMERA_TELE_BURST, protocol.CMD_NOTIFY_BURST_STATE),
    (protocol.CMD_CAMERA_TELE_START_RECORD, protocol.CMD_NOTIFY_RECORD_STATE),
    (protocol.CMD_CAMERA_TELE_START_TIMELAPSE_PHOTO, protocol.CMD_NOTIFY_TIMELAPSE_STATE),
    (protocol.CMD_CAMERA_WIDE_PHOTOGRAPH, protocol.CMD_NOTIFY_WIDE_FUNCTION_STATE),
    (protocol.CMD_CAMERA_WIDE_PHOTOGRAPH, protocol.CMD_NOTIFY_PHOTO_STATE),
    (protocol.CMD_ASTRO_START_GOTO_DSO, protocol.CMD_NOTIFY_STATE_ASTRO_TRACKING),
    (protocol.CMD_ASTRO_START_GOTO_DSO, protocol.CMD_ASTRO_STOP_GOTO),
    (protocol.CMD_ASTRO_START_GOTO_SOLAR_SYSTEM, protocol.CMD_NOTIFY_STATE_ASTRO_TRACKING),
    (protocol.CMD_ASTRO_START_GOTO_SOLAR_SYSTEM, protocol.CMD_ASTRO_STOP_GOTO),
    (protocol.CMD_ASTRO_STOP_GOTO, protocol.CMD_NOTIFY_STATE_ASTRO_TRACKING),
    (protocol.CMD_ASTRO_START_CALIBRATION,protocol.CMD_ASTRO_STOP_CALIBRATION),
    (protocol.CMD_ASTRO_START_CALIBRATION,protocol.CMD_NOTIFY_STATE_ASTRO_CALIBRATION),
    (protocol.CMD_ASTRO_START_CAPTURE_RAW_LIVE_STACKING, protocol.CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING),
    (protocol.CMD_ASTRO_START_WIDE_CAPTURE_LIVE_STACKING, protocol.CMD_NOTIFY_STATE_WIDE_CAPTURE_RAW_LIVE_STACKING),
    # Field-confirmed (Aug 2026): during a wide session, the firmware
    # sends CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING (the tele-named
    # one) instead of/alongside the wide-named one - same pattern as the
    # photo/progress notifications above.
    (protocol.CMD_ASTRO_START_WIDE_CAPTURE_LIVE_STACKING, protocol.CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING),
    (protocol.CMD_ASTRO_START_TELE_MOSAIC, protocol.CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING),
    (protocol.CMD_ASTRO_CONTINUE_SHOOTING, protocol.CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING),
    (protocol.CMD_CAMERA_TELE_SET_EXP_MODE, protocol.CMD_NOTIFY_TELE_SET_PARAM),
    (protocol.CMD_CAMERA_TELE_SET_EXP, protocol.CMD_NOTIFY_TELE_SET_PARAM),
    (protocol.CMD_CAMERA_TELE_SET_GAIN, protocol.CMD_NOTIFY_TELE_SET_PARAM),
    (protocol.CMD_CAMERA_WIDE_SET_EXP_MODE, protocol.CMD_NOTIFY_WIDE_SET_PARAM),
    (protocol.CMD_CAMERA_WIDE_SET_EXP, protocol.CMD_NOTIFY_WIDE_SET_PARAM),
    (protocol.CMD_CAMERA_WIDE_SET_GAIN, protocol.CMD_NOTIFY_WIDE_SET_PARAM),
    (protocol.CMD_ASTRO_GO_LIVE, protocol.CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING),
    (protocol.CMD_ASTRO_GO_LIVE, protocol.CMD_NOTIFY_STATE_WIDE_CAPTURE_RAW_LIVE_STACKING),
    (protocol.CMD_ASTRO_STOP_CAPTURE_RAW_LIVE_STACKING, protocol.CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING),
    (protocol.CMD_ASTRO_STOP_WIDE_CAPTURE_LIVE_STACKING, protocol.CMD_NOTIFY_STATE_WIDE_CAPTURE_RAW_LIVE_STACKING),
    # Field-confirmed (Aug 2026): same tele-name-reused-for-wide pattern
    # as CMD_ASTRO_START_WIDE_CAPTURE_LIVE_STACKING above, but for STOP.
    (protocol.CMD_ASTRO_STOP_WIDE_CAPTURE_LIVE_STACKING, protocol.CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING),
    (protocol.CMD_ASTRO_START_EQ_SOLVING, protocol.CMD_NOTIFY_EQ_SOLVING_STATE),
    (protocol.CMD_RGB_POWER_REBOOT, protocol.CMD_NOTIFY_POWER_OFF),
    (protocol.CMD_RGB_POWER_POWER_DOWN, protocol.CMD_NOTIFY_POWER_OFF),
    (protocol.CMD_RGB_POWER_POWERIND_ON, protocol.CMD_NOTIFY_POWER_IND_STATE),
    (protocol.CMD_RGB_POWER_POWERIND_OFF, protocol.CMD_NOTIFY_POWER_IND_STATE),
    (protocol.CMD_RGB_POWER_OPEN_RGB, protocol.CMD_NOTIFY_RGB_STATE),
    (protocol.CMD_RGB_POWER_CLOSE_RGB, protocol.CMD_NOTIFY_RGB_STATE),
    # User-confirmed Sep 2026, real Dwarf 2 test + matching pcap of the
    # official app doing the same thing: D2's firmware never sends the
    # dedicated cmd=16703 response for this param (unlike D3/Mini,
    # which do) - only this push notification ever arrives, for BOTH
    # our code and the official app. See this same pair's own elif
    # branch (self.command==CMD_PARAM_SET_GENERAL_INT_PARAM and
    # WsPacket_message.cmd==CMD_NOTIFY_GENERAL_INT_PARAM) for the
    # decode/caching side of this fallback - process_command() here is
    # a SEPARATE gate that needed the same pair added, or a correctly-
    # decoded result still gets discarded as "not the response we were
    # waiting for" one layer up.
    (protocol.CMD_PARAM_SET_GENERAL_INT_PARAM, protocol.CMD_NOTIFY_GENERAL_INT_PARAM),
}

# ID-to-name mapping
ID_TELE_PARAM_NAMES = {
    0: "Exposure",
    1: "Gain",
    2: "White Balance",
    3: "Brightness",
    4: "Contrast",
    5: "Hue",
    6: "Saturation",
    7: "Sharpness",
    8: "IR Cut"
}

ID_WIDE_PARAM_NAMES = {
    0: "Exposure",
    1: "Gain",
    2: "White Balance",
    3: "Brightness",
    4: "Contrast",
    5: "Hue",
    6: "Saturation",
    7: "Sharpness",
}

ID_FEATURE_PARAM_NAMES = {
    0: "Astro binning",
    1: "Astro img_to_take",
    2: "Astro format",
    3: "Burst count",
    4: "TimeLapse interval",
    5: "TimeLapse totalTime",
    6: "Panorama row",
    7: "Panorama col",
    8: "Astro display source",
    9: "Burst interval",
    10: "Telephoto video resolution",
    11: "Telephoto video fps",
    12: "Wide-angle video resolution",
    13: "Wide-angle video fps",
    14: "Astro ai enhance",
    15: "Astro mosaic sub img to take",
}


# MODULE_PANORAMA (10) request commands answered with a ComResponse. The
# manual-framing ones (15509-15513) and the framing notifications are
# UNOFFICIAL additions to protocol.proto / notify.proto (see there).
# NOTE: the device answers START_GRID / START_EULER_RANGE only when the
# panorama ENDS (even unsolicited after a 15513 start) - a start is
# acknowledged by CMD_NOTIFY_PANORAMA_STATE = running instead, see below.
PANORAMA_RESPONSE_CMDS = frozenset({
    protocol.CMD_PANORAMA_START_GRID,
    protocol.CMD_PANORAMA_STOP,
    protocol.CMD_PANORAMA_START_EULER_RANGE,
    protocol.CMD_PANORAMA_START_FRAMING,
    protocol.CMD_PANORAMA_STOP_FRAMING,
    protocol.CMD_PANORAMA_UPDATE_FRAMING_RECT,
    protocol.CMD_PANORAMA_STOP_FRAMING_AND_START_GRID,
})
PANORAMA_START_CMDS = frozenset({protocol.CMD_PANORAMA_START_GRID, protocol.CMD_PANORAMA_START_EULER_RANGE})

# CMD_NOTIFY_TELE_FUNCTION_STATE's function_id for a panorama, on old
# firmware only (old JS client); never sent by the V3 firmware.
PANORAMA_FUNCTION_ID = 6

def fct_log_detail_tele_param(param):
    if not param:
        log.warning("No tele params found in response.")
        return
    # Get id and index
    id_value = param.get('id')
    index_value = param.get('index')
    auto_mode = param.get('auto_mode')
    value = param.get('continue_value')
    
    # Look up readable name
    id_name = ID_TELE_PARAM_NAMES.get(id_value, f"Unknown_ID_{id_value}")

    # Log it
    log.info(f"Logging TELE Param - Name: {id_name}, ID: {id_value}, Index: {index_value}, Auto: {auto_mode}, Value: {value}")

def fct_log_detail_wide_param(param):
    if not param:
        log.warning("No wide params found in response.")
        return
    # Get id and index
    id_value = param.get('id')
    index_value = param.get('index')
    auto_mode = param.get('auto_mode')
    value = param.get('continue_value')
    
    # Look up readable name
    id_name = ID_WIDE_PARAM_NAMES.get(id_value, f"Unknown_ID_{id_value}")

    # Log it
    log.info(f"Logging WIDE Param - Name: {id_name}, ID: {id_value}, Index: {index_value}, Auto: {auto_mode}, Value: {value} ")

def fct_log_feature_param(param):
    if not param:
        log.warning("No feature params found in response.")
        return
    # Get id and index
    id_value = param.get('id')
    index_value = param.get('index')
    auto_mode = param.get('auto_mode')
    value = param.get('continue_value')
    
    # Look up readable name
    id_name = ID_FEATURE_PARAM_NAMES.get(id_value, f"Unknown_ID_{id_value}")

    # Log it
    log.info(f"Logging ID_FEATURE_PARAM_NAMES Param - Name: {id_name}, ID: {id_value}, Index: {index_value}, Auto: {auto_mode}, Value: {value} ")

def process_command(command, result):
    # If the result matches the command, accept it by default
    if command == result:
        log.debug("Result matches command, accepting by default:", result)
        return result
    # Otherwise, check if the (command, result) pair is in the valid pairs
    elif (command, result) in VALID_PAIRS:
        log.debug("Valid result for command:", result)
        return result
    else:
        # Invalid pair, ignore and wait
        log.debug("Ignoring result, waiting for the correct response.")
        return None

def ws_uri(dwarf_ip):
    return f"ws://{dwarf_ip}:9900"

def getErrorCodeValueName(ErrorCode):

    try:
        ValueName = protocol.DwarfErrorCode.Name(ErrorCode)
    except ValueError:
        ValueName =""
        pass
    return ValueName

def getDwarfCMDName(DwarfCMDCode):

    try:
        ValueName = protocol.DwarfCMD.Name(DwarfCMDCode)
    except ValueError:
        ValueName =""
        pass
    return ValueName

def getAstroStateName(AstroStateCode):

    try:
        ValueName = notify.AstroState.Name(AstroStateCode)
    except ValueError:
        ValueName =""
        pass
    return ValueName

def getOperationStateName(OperationStateCode):

    try:
        ValueName = notify.OperationState.Name(OperationStateCode)
    except ValueError:
        ValueName =""
        pass
    return ValueName

def getPowerStateName(PowerStateCode):

    return "ON" if PowerStateCode else "OFF"

class StopClientException(Exception):
    pass

# new version protobuf enabled
# use a Class
def _plausible_temperature(value) -> bool:
    """A Dwarf temperature in degrees C - not a placeholder such as the
    -270 sent before its first measure after starting."""
    return value is not None and -60 <= value <= 120


class WebSocketClient:
    # use init just once or after error connecting
    Init_Send_TeleGetSystemWorkingState = True;

    # set_param_lib() wins over the values given at connection time
    @property
    def ping_interval_task(self):
        return get_override("ping_interval", self._ping_interval_task)

    @ping_interval_task.setter
    def ping_interval_task(self, value):
        self._ping_interval_task = value

    @property
    def abort_timeout(self):
        return get_override("inactivity_timeout", self._abort_timeout)

    @abort_timeout.setter
    def abort_timeout(self, value):
        self._abort_timeout = value

    def __init__(self, loop, uri, client_id, ping_interval_task=5):
        self.loop = loop
        self.websocket = False
        self.result = False
        self.uri = uri
        self.start_client = False
        self.stop_client = False
        self.message = None
        self.command = None
        self.module_id = None
        self.type_id = None
        self.target_name = ""
        self.client_id = client_id
        self.ping_interval_task = ping_interval_task
        self.ping_task = None
        self.receive_task = None
        self.message_init_task = None
        self.abort_tasks = None
        self.abort_timeout = 900
        self.reset_timeout = True
        self.stop_task = asyncio.Event()
        self.result_queue = asyncio.Queue()
        self.result_queue_locked = asyncio.Lock()
        self.wait_pong = False
        self.ping_sent_at = None
        # Set when a PING goes unanswered for too long (see
        # send_ping_periodically() below) - a genuine, enforced timeout,
        # unlike the pre-existing wait_pong bookkeeping alone, which
        # tracked "waiting for a pong" but never escalated a missed one
        # into anything: the ping loop just kept re-checking once a
        # second forever, so a silent radio drop (Wi-Fi interference
        # that never formally closes the socket) was never detected by
        # ping/pong at all - only websocket.state != OPEN was, which is
        # a lower-level protocol closure, a different failure mode.
        self.PingTimeoutError = False
        self.stopcalibration = False
        # Name of the target the Dwarf is tracking / capturing, as sent by
        # the device in its tracking and capture progress notifications -
        # known whoever started the capture (this client, another app, a
        # native shooting schedule). "" until one of them is received.
        self.currentTargetName = ""
        self.takePhotoStarted = False
        self.takeWidePhotoStarted = False
        self.AstroCapture = False
        self.AstroWideCapture = False
        self.RestartAstroCapture = False
        self.RestartAstroWideCapture = False
        # V3: the last ResGetDeviceStateInfo we successfully parsed - see
        # perform_get_device_state_info_full() in dwarf_utils.py. This is
        # an ANSWER TO A REQUEST WE SENT, so unlike self.AstroCapture/
        # takePhotoStarted/takeWidePhotoStarted (which only update on
        # notifications matching self.command == the exact command WE
        # last issued - see the CMD_ASTRO_START_CAPTURE_RAW_LIVE_STACKING
        # etc. blocks below), it reflects the device's REAL, current
        # camera/motor state at query time regardless of what started
        # whatever is currently running there (this process, the official
        # app, or an on-device native shooting-schedule task) - it's a
        # fresh, explicit query/response, not a passively-matched push.
        self.last_device_state_info = None
        # Panorama progress/state, updated from push notifications whoever
        # started it (see the CMD_NOTIFY_PANORAMA_PROGRESS block):
        # running None = unknown, True after function state 1, False after 0.
        self.panorama_state = {
            "running": None, "completed": None, "total": None, "updated": None,
            "framing": None, "rect": None, "fov": None, "preview_webp": None,
        }
        # Same reasoning as last_device_state_info above, for
        # CMD_GET_ALL_SHOOTING_SCHEDULE (16102) - perform_get_all_
        # shooting_schedule() only ever returned the bare code, so there
        # was no way to see what's actually stored on the device (user-
        # reported Sep 2026: "je ne vois pas le schedule dans la fenêtre
        # de astro_dwarf_session" - no visibility at all after a sync).
        self.last_all_shooting_schedule = None
        # Per-motor-id cache of the last ResMotorPosition read - same gap
        # as last_device_state_info/last_all_shooting_schedule above:
        # CMD_STEP_MOTOR_GET_POSITION's real .position value was only
        # ever logged, never returned to any caller (user-requested Sep
        # 2026: needed this to empirically find the Dwarf Mini's own
        # "positioning" reference angles for motor_action() - D2/D3 have
        # hardcoded end_position values there already, Mini doesn't).
        self.last_motor_position = {}  # {motor_id: ResMotorPosition}
        # Megastack (CMD_ASTRO_START_RESTACK): the last check / start
        # response, and the last state of each device task from
        # CMD_NOTIFY_EXCLUSIVE_SYSTEM_IO_TASK_STATE ({task_id: {"state",
        # "result_dir", "updated"}}) - for perform_check_restackable() /
        # perform_start_restack() / get_task_state().
        self.last_restack_check = None   # astro.ResIsImageStackable
        self.last_restack_start = None   # astro.ResRepostprocess
        self.last_restack_stop = None    # code of CMD_ASTRO_STOP_RESTACKED's reply
        self.task_states = {}
        # The task last seen running (TASK_ID_*), to tell when it ends - the
        # Dwarf then reports TASK_ID_IDLE (field-seen Oct 2026, a megastack:
        # 109-byte RUNNING notifications, then a 105-byte one and 8-byte
        # idle ones)
        self.active_task_id = None
        # CMD_NOTIFY_ALBUM_UPDATE: when the album last changed and its
        # media_type (4 during a megastack); CMD_NOTIFY_SWITCH_SHOOTING_MODE:
        # the shooting mode switched to
        self.last_album_update = None   # {"media_type", "updated"}
        self.last_shooting_mode = None  # {"state", "source_mode", "dst_mode", "updated"}
        # User-requested (Sep 2026): the DEVICE_OCCUPIED handler below
        # already builds a clear, actionable message when the device
        # refuses a connection (close code 4409 - another client, likely
        # the official app, already connected) - but it only ever
        # reached the log file, never the astro_dwarf_session UI itself,
        # which just showed a generic "Connection failed". Stashed here
        # so a caller can surface the REAL reason after a failed connect
        # attempt, same pattern as last_device_state_info etc.
        self.last_connection_error = None
        self.startEQSolving = False
        # EQ Solving position feedback (user-requested Sep 2026: "un
        # retour de la position EQ dans l'interface... sans besoin de
        # lire les logs") - azi_err/alt_err were already being decoded
        # from CMD_ASTRO_START_EQ_SOLVING's own response and logged,
        # but never cached/exposed anywhere the UI could read them.
        # None until a real response has been decoded at least once.
        self.eqAziErr = None
        self.eqAltErr = None
        self.toDoSetExpMode = False
        self.toDoSetExp = False
        self.toDoSetGain = False
        self.toDoSetWideExpMode = False
        self.toDoSetWideExp = False
        self.toDoSetWideGain = False
        self.takePhotoCount = 0
        self.takePhotoStacked = 0
        self.takeMosaicCount = 0
        self.takeMosaicStacked = 0
        self.takeWidePhotoCount = 0
        self.takeWidePhotoStacked = 0
        self.InitHostReceived = False
        self.ErrorConnection = False
        self.BatteryLevelDwarf = None
        self._battery_set_at = None   # time.monotonic() of the shown value
        # CMD_NOTIFY_POWER_OFF received (user-asked Oct 2026: a capture
        # ended short by an empty battery said so) - kept after the
        # disconnect that follows it
        self.PowerOffNotified = False
        self.IsChargingDwarf = None  # None until the first CMD_NOTIFY_CHARGE
        self.availableSizeDwarf = None
        self.totalSizeDwarf = None
        self.TemperatureLevelDwarf = None
        self.CmosTemperatureDwarf = {}  # keyed by camera_type (0=tele, 1=wide)
        self.StreamTypeDwarf = None
        self.StreamTypeByCamera = {}  # keyed by cam_id (0=tele, 1=wide) - see CMD_NOTIFY_STREAM_TYPE handling below
        self.needsContinueShooting = False  # see CODE_ASTRO_DARK_TEMP_MISMATCH handling below - set True when the device needs an explicit CMD_ASTRO_CONTINUE_SHOOTING follow-up
        self.needsContinueShootingPhoto = False  # per-camera-type variants (user-added Sep 2026) - set/cleared independently for tele vs wide, see the CMD_ASTRO_CONTINUE_SHOOTING RUNNING handling below
        self.needsContinueShootingWide = False
        self.FocusValueDwarf = None
        self.PowerIndStateDwarf = None
        self.RgbIndStateDwarf = None
        # V3: cache of the latest CMD_NOTIFY_GENERAL_INT_PARAM received
        # (CAMERA_PARAMS module, 15). This is the "push" mechanism through
        # which the V3 firmware communicates current values (exposure,
        # gain, etc.) - there is no explicit GET command in this module,
        # unlike the V2 CAMERA_TELE module. Key = param_id (uint64),
        # value = dict {"mode": int, "value": int}. See MIGRATION_V3.md.
        self.cameraParamsDwarf = {}

        # TEST_CALIBRATION : Test Calibration Packet or Goto Packet
        # Test Mode : Calibration Packet => TEST_CALIBRATION = True
        # Production Mode GOTO Packet => TEST_CALIBRATION = False (default)
        self.modeCalibration = False

    def initialize_once(self):

        if self.Init_Send_TeleGetSystemWorkingState:
            # Perform the initialization logic here
            log.info("Initializing...")

            data_config = dwarf_python_api.get_config_data.get_config_data()
            if data_config['calibration']:
                self.modeCalibration = True
            if data_config['timeout_cmd']:
                self.abort_timeout = int(data_config.get('timeout_cmd', 900))
        else:
            log.info("Already initialized.")
            
    def initialize_count(self):
        self.takePhotoCount = 0
        self.takePhotoStacked = 0
        self.takeMosaicCount = 0
        self.takeMosaicStacked = 0
        self.takeWidePhotoCount = 0
        self.takeWidePhotoStacked = 0

    async def abort_tasks_timeout(self, timeout):

        try:
            count = 0
            self.abort_timeout = timeout
            log.info(f'TIMEOUT: init to {timeout}s')
            await asyncio.sleep(0.02)
            while not self.stop_task.is_set() and count <= self.abort_timeout:
                await asyncio.sleep(1)
                if self.abort_timeout > 0:
                    count += 1
                if self.reset_timeout:
                    log.info(f'TIMEOUT: Reset, CMD received')
                    self.reset_timeout = False
                    count = 0
            if not self.stop_task.is_set() and count > self.abort_timeout:
                log.warning(f'TIMEOUT: triggered after {self.abort_timeout}s')
        except asyncio.CancelledError as e:
            log.info(f'TIMEOUT: Cancelled {e}')
            pass
        except Exception as e:
            # Handle other exceptions
            log.error(f"TIMEOUT: Unhandled exception: {e}")
        finally:
            # Perform cleanup if needed
            if (not self.stop_task.is_set()):
                log.info("TIMEOUT function set stop_task.")
                self.stop_task.set()
            log.info("TERMINATING TIMEOUT function.")

    async def send_ping_periodically(self):
        if not self.websocket:
            log.error("Error No WebSocket in send_ping_periodically")
            self.stop_task.set()

        try:
            await asyncio.sleep(2)
            while not self.stop_task.is_set():
                if not self.websocket or self.websocket.state != websockets.protocol.OPEN:
                    log.error("WebSocket connection is not open.")
                    self.stop_task.set()
                elif (not self.wait_pong):
                    # Adjust the interval based on your requirements
                    log.info("Sent a PING frame")

                    # Python by defaut sends a frame OP_CODE Ping with 4 bytes
                    # The dwarf II respond by a frame OP_CODE Pong with no data
                    await self.websocket.ping("")
                    await self.websocket.send("ping")
                    # Signal to Receive to Wait the Pong Frame
                    self.wait_pong = True
                    self.ping_sent_at = time.monotonic()
                    await asyncio.sleep(self.ping_interval_task)
                else:
                    # Still waiting on the previous pong. Previously this
                    # just kept looping forever with no deadline - a
                    # silent radio drop (socket never formally closed,
                    # just stops delivering anything) would leave
                    # wait_pong True indefinitely without ever being
                    # treated as a disconnect. If more than N x the ping
                    # interval has passed with no pong (and no OTHER
                    # message either - see the receive loop's own reset
                    # of ping_sent_at on any message, above), treat the
                    # connection as dead.
                    #
                    # Multiplier raised 2->3 (user-reported Sep 2026,
                    # real hardware log): pong latency climbed as high as
                    # ~9-10s during active heavy stacking, well under the
                    # OLD 20s cutoff (10s ping_interval x2) but close
                    # enough that a forced disconnect fired only 0.6s
                    # before the pong actually arrived. 3x gives a
                    # comfortable margin above that observed worst case
                    # while the any-message reset above already handles
                    # the common case of the device staying genuinely
                    # responsive just not to the ping itself specifically.
                    if (
                        self.ping_sent_at is not None
                        and time.monotonic() - self.ping_sent_at > self.ping_interval_task * 3
                    ):
                        log.error(
                            f"No pong received within {self.ping_interval_task * 3}s - "
                            "treating connection as dead."
                        )
                        self.PingTimeoutError = True
                        self.stop_task.set()
                    else:
                        await asyncio.sleep(1)
            await asyncio.sleep(0.02)

        except websockets.ConnectionClosedOK as e:
            log.error(f'Ping: ConnectionClosedOK', e)
            pass
        except websockets.ConnectionClosedError as e:
            log.error(f'Ping: ConnectionClosedError', e)
            pass
        except asyncio.CancelledError:
            log.info("Ping Cancelled.")
            pass
        except Exception as e:
            # Handle other exceptions
            log.error(f"Ping: Unhandled exception: {e}")
            if (not self.stop_task.is_set()):
                log.error("PING function set stop_task.")
                self.stop_task.set()
            await asyncio.sleep(1)
        finally:
            # Perform cleanup if needed
            log.info("TERMINATING PING function.")

    async def result_receive_messages(self, cmd_send, cmd_recv, result, message, code, azi_err=None, alt_err=None):
        try:
            log.info("result_receive_messages.")
            result_message = { 'cmd_send' : cmd_send, 'cmd_recv' : cmd_recv, 'result' : result, 'message' : message, 'code': code}
            # azi_err/alt_err (user-identified Sep 2026): optional, only
            # added when the caller actually has them (EQ Solving's own
            # success path below) - conditional, not unconditional-with-
            # None-default, because get_result_polar_value() (dwarf_utils.
            # py) checks `'azi_err' in result_cnx` to decide whether real
            # values are present; always adding the keys (even as None)
            # would make that check pass for every OTHER call site too,
            # then crash on decimal_to_dms(None). This was previously
            # unreachable dead code - result_receive_messages() never
            # carried these two fields at all, so get_result_polar_value()
            # always fell through to its own "no result value" branch.
            if azi_err is not None:
                result_message['azi_err'] = azi_err
            if alt_err is not None:
                result_message['alt_err'] = alt_err
            log.info(result_message)
            async with self.result_queue_locked:
                await self.result_queue.put(result_message)
            log.info("end result_receive_messages.")
        except Exception as e:
            # Handle other exceptions
            log.error(f"result_receive_messages: Unhandled exception: {e}")
        finally:
            # Perform cleanup if neede
            log.info("End result_receive_messages.")

    async def result_notification_messages(self, cmd_send, cmd_recv, result, message, code):
        try:
            log.debug("result_notification_messages.")
            # Resets the SAME watchdog send_message() resets (see its
            # own "# reset time out" comment) - user-reported Sep 2026,
            # real overnight log: a healthy, actively-stacking capture
            # got forcibly disconnected after exactly 900s (abort_
            # timeout's own default) because reset_timeout was ONLY
            # ever set on an OUTGOING command, never on an incoming
            # notification - so a capture running longer than 900s with
            # no outgoing command needed in between (the normal case:
            # once a capture is running, all that arrives is these
            # progress notifications) would always eventually trip the
            # watchdog and tear down a perfectly fine connection. This
            # function is the single place EVERY notification handler
            # already funnels through (current_count/stacked_count
            # progress, and many others), so resetting here once covers
            # all of them without touching each call site individually.
            self.reset_timeout = True
            notification_message = { 'cmd_send' : cmd_send, 'cmd_recv' : cmd_recv, 'result' : result, 'message' : message, 'code': code, 'notification' : True}
            log.debug(notification_message)
            log.notice(notification_message['message'])
            async with self.result_queue_locked:
                await self.result_queue.put(notification_message)
            log.info("end result_notification_messages.")
        except Exception as e:
            # Handle other exceptions
            log.error(f"result_notification_messages: Unhandled exception: {e}")
        finally:
            # Perform cleanup if neede
            log.info("End result_notification_messages.")

    async def receive_messages(self):
        if not self.websocket:
            log.error("Error No WebSocket in receive_messages")
            self.stop_task.set()

        try:
            await asyncio.sleep(2)
            while not self.stop_task.is_set() or self.wait_pong:
                await asyncio.sleep(0.02)
                log.info("Wait for frames")

                # self.websocket is False once the connection is closed (a
                # POWER_OFF notification, user log Oct 2026: "'bool' object
                # has no attribute 'state'")
                if not self.websocket or self.websocket.state != websockets.protocol.OPEN:
                    log.error("WebSocket connection is not open.")
                    self.wait_pong = False
                    self.stop_task.set()
                else:
                    message = await self.websocket.recv()
                    if (message):
                        # Refresh the pong watchdog clock on ANY message,
                        # not just an explicit "pong" reply (user-
                        # suggested Sep 2026, real hardware log: 20s
                        # pong-timeout disconnects mid-session, while
                        # CMD_NOTIFY_WAIT_SHOOTING_PROGRESS/CMD_NOTIFY_
                        # LONG_EXP_PROGRESS notifications kept arriving
                        # throughout - proof the connection was genuinely
                        # alive, the device was just too busy actively
                        # stacking to prioritize the ping reply itself).
                        # Generalized to ANY received message rather than
                        # naming only those two notification types, so
                        # it also covers CMD_NOTIFY_PROGRESS_CAPTURE_RAW_
                        # LIVE_STACKING and anything else the device
                        # sends unprompted during a run.
                        if self.wait_pong:
                            self.ping_sent_at = time.monotonic()
                        if isinstance(message, str):
                            log.info("Receiving...")
                            log.info(message)
                            if (message =="pong"):
                                 self.wait_pong = False
                        elif isinstance(message, bytes):
                            log.info("------------------")
                            log.info("Receiving...  data")

                            WsPacket_message = base__pb2.WsPacket()
                            WsPacket_message.ParseFromString(message)
                            log.debug(f"receive cmd >> {WsPacket_message.cmd} type >> {WsPacket_message.type}")
                            log.debug(f">> {getDwarfCMDName(WsPacket_message.cmd)}")
                            log.debug(f"msg data len is >> {len(WsPacket_message.data)}")
                            log.info("------------------")

                            # CMD_NOTIFY_WS_HOST_SLAVE_MODE = 15223; // Leader/follower mode notification
                            if (WsPacket_message.cmd==protocol.CMD_NOTIFY_WS_HOST_SLAVE_MODE):
                                ResNotifyHostSlaveMode_message = notify.HostSlaveMode()
                                ResNotifyHostSlaveMode_message.ParseFromString(WsPacket_message.data)

                                log.info("Decoding CMD_NOTIFY_WS_HOST_SLAVE_MODE")
                                log.debug(f"receive Host/Slave data >> {ResNotifyHostSlaveMode_message.mode}")
                                log.debug(f"receive Host/Slave lock >> {ResNotifyHostSlaveMode_message.lock}")

                                # Host = 0 Slave = 1
                                if (ResNotifyHostSlaveMode_message.mode == 1):
                                    self.InitHostReceived = False
                                    log.debug("SLAVE_MODE >> EXIT")
                                    log.warning("SLAVE MODE detected")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.WARNING, "Error SLAVE MODE", ERROR_SLAVEMODE)
                                    await asyncio.sleep(1)
                                else:
                                    if (WsPacket_message.cmd==protocol.CMD_SYSTEM_SET_MASTERLOCK):
                                        log.info("Success SET HOST OK >> EXIT")
                                        log.success("Success SET HOST")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success SET HOST MODE ", 0)
                                    else: 
                                        self.InitHostReceived = True
                                        log.info("Continue Decoding CMD_NOTIFY_WS_HOST_SLAVE_MODE")
                                        log.info("Result Sent for CMD_NOTIFY_WS_HOST_SLAVE_MODE")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK HOST MODE", ResNotifyHostSlaveMode_message.mode)

                            # CMD_SYSTEM_SET_MASTERLOCK = 13004; // Set HOST mode
                            if (WsPacket_message.cmd==protocol.CMD_SYSTEM_SET_MASTERLOCK):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.info("Decoding CMD_SYSTEM_SET_MASTERLOCK")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                # OK = 0; // No Error
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CMD_SYSTEM_SET_MASTERLOCK CODE {ComResponse_message.code} {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error SET HOST MODE", ComResponse_message.code)
                                else :
                                    log.info("Success SET HOST OK >> EXIT")
                                    log.success("Success SET HOST")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success SET HOST MODE ", ComResponse_message.code)

                            # --- V3: "entering astro mode" handshake (MODULE_DEVICE_CONFIG module, 14) ---
                            # Replaces, in V3, the direct camera opening (CMD_CAMERA_TELE_OPEN_CAMERA)
                            # as the blocking step required before any ASTRO/CAMERA command.

                            # CMD_GLOBAL_TASK_GET_DEVICE_STATE_INFO = 16405
                            if (WsPacket_message.cmd == protocol.CMD_GLOBAL_TASK_GET_DEVICE_STATE_INFO):
                                ResGetDeviceStateInfo_message = task_center.ResGetDeviceStateInfo()
                                ResGetDeviceStateInfo_message.ParseFromString(WsPacket_message.data)
                                self.last_device_state_info = ResGetDeviceStateInfo_message

                                log.info("Decoding CMD_GLOBAL_TASK_GET_DEVICE_STATE_INFO")
                                log.debug(f"receive code >> {ResGetDeviceStateInfo_message.code}")
                                log.debug(f"receive shooting_mode >> {ResGetDeviceStateInfo_message.shooting_mode}")

                                # Diagnostic: list of (shooting_mode, shooting_techs) pairs
                                # that the device actually knows about. This is the most
                                # reliable source to identify which mode value to use for
                                # simple photo (non-astro), without having to guess it.
                                log.notice("--- shooting_mode_and_techs (V3 diagnostic) ---")
                                for smt in ResGetDeviceStateInfo_message.shooting_mode_and_techs:
                                    log.notice(
                                        f"  shooting_mode={smt.shooting_mode} "
                                        f"parent_shooting_mode={smt.parent_shooting_mode} "
                                        f"shooting_techs={list(smt.shooting_techs)}"
                                    )
                                log.notice("--- end shooting_mode_and_techs ---")

                                if (ResGetDeviceStateInfo_message.code != protocol.OK):
                                    log.error(f"Error CMD_GLOBAL_TASK_GET_DEVICE_STATE_INFO CODE {ResGetDeviceStateInfo_message.code} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error GET DEVICE STATE INFO", ResGetDeviceStateInfo_message.code)
                                else:
                                    # Populate StreamTypeByCamera from this
                                    # full-state read (user-reported Sep
                                    # 2026: reconnecting to an ALREADY
                                    # RUNNING Dwarf left StreamTypeByCamera
                                    # empty/stale, since the only other
                                    # writer is CMD_NOTIFY_STREAM_TYPE - a
                                    # PUSH notification the firmware only
                                    # sends on an actual mode CHANGE, never
                                    # on demand. ResGetDeviceStateInfo
                                    # already carries the CURRENT stream
                                    # type for both cameras (tele_camera_
                                    # state_info.stream_type / wide_camera_
                                    # state_info.stream_type), so extract it
                                    # here rather than leaving the caller to
                                    # wait indefinitely for a notification
                                    # that may never arrive if the Dwarf's
                                    # mode hasn't changed since it powered
                                    # on. Assigned unconditionally (not
                                    # diffed against `previous` like the
                                    # push handler does) since this is a
                                    # fresh full-state snapshot, not an
                                    # incremental update - it should always
                                    # win over a stale/missing prior value.
                                    self.StreamTypeByCamera[0] = ResGetDeviceStateInfo_message.tele_camera_state_info.stream_type.stream_type
                                    self.StreamTypeByCamera[1] = ResGetDeviceStateInfo_message.wide_camera_state_info.stream_type.stream_type
                                    self.StreamTypeDwarf = self.StreamTypeByCamera[0]
                                    log.notice(
                                        "StreamTypeByCamera from GET_DEVICE_STATE_INFO: "
                                        f"tele={self.StreamTypeByCamera[0]} wide={self.StreamTypeByCamera[1]}"
                                    )
                                    # Battery, charging and storage from the
                                    # same snapshot (user-reported Oct 2026:
                                    # nothing shown for a Dwarf Mini) - the
                                    # CMD_NOTIFY_ELE / CHARGE / SDCARD_INFO
                                    # handlers only fill them when the Dwarf
                                    # pushes one, which it may not do after a
                                    # connection while nothing changes.
                                    state_info = ResGetDeviceStateInfo_message.device_state_info
                                    if ResGetDeviceStateInfo_message.HasField("device_state_info"):
                                        if state_info.HasField("battery_info"):
                                            self.BatteryLevelDwarf = state_info.battery_info.percentage
                                            self._battery_set_at = time.monotonic()
                                        if state_info.HasField("charging_state"):
                                            self.IsChargingDwarf = (state_info.charging_state.state == 2)
                                        if state_info.HasField("storage_info") and state_info.storage_info.total_size:
                                            self.availableSizeDwarf = state_info.storage_info.available_size
                                            self.totalSizeDwarf = state_info.storage_info.total_size
                                        # The Mini doesn't push CMD_NOTIFY_TEMPERATURE
                                        # (user log, Oct 2026: only the D3 did)
                                        # -270 or so before the Dwarf's first
                                        # measure after starting (user-seen):
                                        # implausible values are left out
                                        if (state_info.HasField("temperature") and state_info.temperature.code == protocol.OK
                                                and _plausible_temperature(state_info.temperature.temperature)):
                                            self.TemperatureLevelDwarf = state_info.temperature.temperature
                                        log.notice(
                                            "From GET_DEVICE_STATE_INFO: "
                                            f"battery={self.BatteryLevelDwarf}% charging={self.IsChargingDwarf} "
                                            f"storage={self.availableSizeDwarf}/{self.totalSizeDwarf} GB "
                                            f"temperature={self.TemperatureLevelDwarf}°C"
                                        )
                                    log.success("Success GET DEVICE STATE INFO")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success GET DEVICE STATE INFO", ResGetDeviceStateInfo_message.code)

                            # CMD_GLOBAL_TASK_MANAGER_SWITCH_SHOOTING_MODE = 16402
                            if (WsPacket_message.cmd == protocol.CMD_GLOBAL_TASK_MANAGER_SWITCH_SHOOTING_MODE):
                                ResSwitchShootingMode_message = task_center.ResSwitchShootingMode()
                                ResSwitchShootingMode_message.ParseFromString(WsPacket_message.data)

                                log.info("Decoding CMD_GLOBAL_TASK_MANAGER_SWITCH_SHOOTING_MODE")
                                log.debug(f"receive code >> {ResSwitchShootingMode_message.code}")
                                log.debug(f"receive shooting_mode_id >> {ResSwitchShootingMode_message.shooting_mode_id}")

                                if (ResSwitchShootingMode_message.code != protocol.OK):
                                    log.error(f"Error CMD_GLOBAL_TASK_MANAGER_SWITCH_SHOOTING_MODE CODE {ResSwitchShootingMode_message.code} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error SWITCH SHOOTING MODE", ResSwitchShootingMode_message.code)
                                else:
                                    log.success(f"Success SWITCH SHOOTING MODE (mode={ResSwitchShootingMode_message.shooting_mode_id})")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success SWITCH SHOOTING MODE", ResSwitchShootingMode_message.shooting_mode_id)

                            # CMD_GLOBAL_TASK_MANAGER_ENTER_CAMERA = 16404 (initialisation camera V3)
                            if (WsPacket_message.cmd == protocol.CMD_GLOBAL_TASK_MANAGER_ENTER_CAMERA):
                                ResEnterCamera_message = task_center.ResEnterCamera()
                                ResEnterCamera_message.ParseFromString(WsPacket_message.data)

                                log.info("Decoding CMD_GLOBAL_TASK_MANAGER_ENTER_CAMERA")
                                log.debug(f"receive code >> {ResEnterCamera_message.code}")
                                log.debug(f"receive shooting_mode_id >> {ResEnterCamera_message.shooting_mode_id}")

                                if (ResEnterCamera_message.code != protocol.OK):
                                    log.error(f"Error CMD_GLOBAL_TASK_MANAGER_ENTER_CAMERA CODE {ResEnterCamera_message.code} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error ENTER CAMERA", ResEnterCamera_message.code)
                                else:
                                    log.success(f"Success ENTER CAMERA (mode={ResEnterCamera_message.shooting_mode_id})")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success ENTER CAMERA", ResEnterCamera_message.shooting_mode_id)

                            # CMD_GLOBAL_TASK_MANAGER_SWITCH_SHOOTING_TECH = 16403
                            if (WsPacket_message.cmd == protocol.CMD_GLOBAL_TASK_MANAGER_SWITCH_SHOOTING_TECH):
                                ResSwitchShootingTech_message = task_center.ResSwitchShootingTech()
                                ResSwitchShootingTech_message.ParseFromString(WsPacket_message.data)

                                log.info("Decoding CMD_GLOBAL_TASK_MANAGER_SWITCH_SHOOTING_TECH")
                                log.debug(f"receive code >> {ResSwitchShootingTech_message.code}")
                                log.debug(f"receive shooting_tech_id >> {ResSwitchShootingTech_message.shooting_tech_id}")

                                if (ResSwitchShootingTech_message.code != protocol.OK):
                                    log.error(f"Error CMD_GLOBAL_TASK_MANAGER_SWITCH_SHOOTING_TECH CODE {ResSwitchShootingTech_message.code} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error SWITCH SHOOTING TECH", ResSwitchShootingTech_message.code)
                                else:
                                    log.success(f"Success SWITCH SHOOTING TECH (tech={ResSwitchShootingTech_message.shooting_tech_id})")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success SWITCH SHOOTING TECH", ResSwitchShootingTech_message.shooting_tech_id)

                            # Panorama notifications (V3 capture, 30 Sep 2026) - recorded on
                            # every arrival, whoever started the panorama, so
                            # perform_get_panorama_state() can be polled during the shoot.
                            if (WsPacket_message.cmd == protocol.CMD_NOTIFY_PANORAMA_PROGRESS):
                                PanoramaProgress_message = notify.PanoramaProgress()
                                PanoramaProgress_message.ParseFromString(WsPacket_message.data)
                                self.panorama_state.update(
                                    completed=PanoramaProgress_message.completed_count,
                                    total=PanoramaProgress_message.total_count,
                                    updated=time.time(),
                                )
                                if self.panorama_state["running"] is None:
                                    self.panorama_state["running"] = True
                                log.info(f"Panorama progress: {PanoramaProgress_message.completed_count} / {PanoramaProgress_message.total_count}")

                            if (WsPacket_message.cmd == protocol.CMD_NOTIFY_PANORAMA_STATE):
                                PanoramaState_message = notify.PanoramaState()
                                PanoramaState_message.ParseFromString(WsPacket_message.data)
                                running = PanoramaState_message.state == notify.OPERATION_STATE_RUNNING
                                was_running = self.panorama_state["running"] is True
                                self.panorama_state.update(running=running, updated=time.time())
                                log.info("Panorama started" if running else "Panorama finished")
                                # START_GRID / START_EULER_RANGE are only answered when the
                                # panorama ends: this notification is the real start ack.
                                # Sent twice in a row by the device (Oct 2026 capture) - ack once.
                                if running and not was_running and self.command in PANORAMA_START_CMDS:
                                    log.success(f"Panorama started (command {self.command})")
                                    await self.result_receive_messages(self.command, self.command, Dwarf_Result.OK, "Panorama started", protocol.OK)

                            if (WsPacket_message.cmd == protocol.CMD_NOTIFY_PANORAMA_FRAMING_STATE):
                                FramingState_message = notify.PanoramaFramingState()
                                FramingState_message.ParseFromString(WsPacket_message.data)
                                framing = FramingState_message.state
                                self.panorama_state.update(framing=framing, updated=time.time())
                                log.debug(f"Panorama framing state >> {framing}")

                            if (WsPacket_message.cmd == protocol.CMD_NOTIFY_PANORAMA_FRAMING_RECT):
                                FramingRect_message = notify.PanoramaFramingRect()
                                FramingRect_message.ParseFromString(WsPacket_message.data)
                                m = FramingRect_message
                                rect = (m.norm_x_tl, m.norm_y_tl, m.norm_x_br, m.norm_y_br)
                                fov = (m.fov_w_deg, m.fov_h_deg) if m.fov_w_deg else self.panorama_state["fov"]
                                self.panorama_state.update(rect=rect, fov=fov, updated=time.time())
                                log.debug(f"Panorama framing rect >> {rect} fov {fov}")

                            if (WsPacket_message.cmd == protocol.CMD_NOTIFY_PANORAMA_FRAMING_PREVIEW):
                                FramingPreview_message = notify.PanoramaFramingPreview()
                                FramingPreview_message.ParseFromString(WsPacket_message.data)
                                if FramingPreview_message.webp:
                                    self.panorama_state["preview_webp"] = FramingPreview_message.webp

                            if (WsPacket_message.cmd == protocol.CMD_NOTIFY_TELE_FUNCTION_STATE):
                                CamFunctionState_message = notify.CamFunctionState()
                                CamFunctionState_message.ParseFromString(WsPacket_message.data)
                                if CamFunctionState_message.function_id == PANORAMA_FUNCTION_ID:
                                    running = CamFunctionState_message.state == notify.OPERATION_STATE_RUNNING
                                    self.panorama_state.update(running=running, updated=time.time())
                                    log.info("Panorama started" if running else "Panorama finished")

                            # MODULE_PANORAMA (10) requests - old grid/euler panorama and the
                            # new manual framing (15509-15513, see dwarf_utils.py's Panorama
                            # section). Reply decoded as a plain ComResponse: an empty reply
                            # parses as code 0 (OK), and any extra field is just ignored.
                            if (WsPacket_message.cmd in PANORAMA_RESPONSE_CMDS and WsPacket_message.cmd == self.command):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.info(f"Decoding PANORAMA command {WsPacket_message.cmd}")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error PANORAMA command {WsPacket_message.cmd} CODE {ComResponse_message.code} {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, f"Error PANORAMA {WsPacket_message.cmd}", ComResponse_message.code)
                                else:
                                    log.info(f"OK PANORAMA command {WsPacket_message.cmd}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, f"Success PANORAMA {WsPacket_message.cmd}", ComResponse_message.code)

                            # CMD_STEP_MOTOR_RUN = 14000; // Motor motion
                            if (WsPacket_message.cmd==protocol.CMD_STEP_MOTOR_RUN):
                                ResNotifyMotor_message = motor.ResMotor()
                                ResNotifyMotor_message.ParseFromString(WsPacket_message.data)

                                log.info("Decoding CMD_STEP_MOTOR_RUN")
                                log.debug(f"receive id data >> {ResNotifyMotor_message.id}")
                                log.debug(f"receive code data >> {ResNotifyMotor_message.code}")

                                # OK = 0; // No Error
                                if (ResNotifyMotor_message.code != protocol.OK):
                                    if (ResNotifyMotor_message.code == protocol.CODE_STEP_MOTOR_NEED_RESET):
                                        log.error(f"Error MOTOR need RESET >> EXIT")

                                    # Signal the ping and receive functions to stop
                                    log.error(f"Error CMD_STEP_MOTOR_RUN CODE {getErrorCodeValueName(ResNotifyMotor_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.WARNING, "Error CMD_STEP_MOTOR_RUN", ResNotifyMotor_message.code)
                                    await asyncio.sleep(1)
                                else :
                                    log.info("Success CMD_STEP_MOTOR_RUN OK >> EXIT")
                                    log.success("Success CMD_STEP_MOTOR_RUN")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "CMD_STEP_MOTOR_RUN", ResNotifyMotor_message.code)

                            # CMD_STEP_MOTOR_STOP = 14002; // Motor stop - ends
                            # the continuous rotation started by RUN
                            if (WsPacket_message.cmd==protocol.CMD_STEP_MOTOR_STOP):
                                ResMotor_message = motor.ResMotor()
                                ResMotor_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_STEP_MOTOR_STOP")
                                log.debug(f"receive id data >> {ResMotor_message.id}")
                                log.debug(f"receive code data >> {ResMotor_message.code}")

                                # OK = 0; // No Error
                                if (ResMotor_message.code != protocol.OK):
                                    log.error(f"Error CMD_STEP_MOTOR_STOP CODE {getErrorCodeValueName(ResMotor_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.WARNING, "Error CMD_STEP_MOTOR_STOP", ResMotor_message.code)
                                else :
                                    log.success("Success CMD_STEP_MOTOR_STOP")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "CMD_STEP_MOTOR_STOP", ResMotor_message.code)

                            # CMD_STEP_MOTOR_RUN_TO = 14001; // Motor motion to
                            if (WsPacket_message.cmd==protocol.CMD_STEP_MOTOR_RUN_TO):
                                ResNotifyMotorPosition_message = motor.ResMotorPosition()
                                ResNotifyMotorPosition_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_STEP_MOTOR_RUN_TO")
                                log.debug(f"receive id data >> {ResNotifyMotorPosition_message.id}")
                                log.debug(f"receive code data >> {ResNotifyMotorPosition_message.code}")
                                log.debug(f"receive position data >> {ResNotifyMotorPosition_message.position}")

                                # The limit stop reached: an answer, not a
                                # failure of the link - its code is handed
                                # back as is, for the caller to decide
                                # (closing the barrel ends against it)
                                if (ResNotifyMotorPosition_message.code == protocol.CODE_STEP_MOTOR_LIMIT_POSITION_HIT):
                                    log.notice(f"CMD_STEP_MOTOR_RUN_TO: limit position reached (position {ResNotifyMotorPosition_message.position:.1f})")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "CMD_STEP_MOTOR_RUN limit position", ResNotifyMotorPosition_message.code)
                                # OK = 0; // No Error
                                elif (ResNotifyMotorPosition_message.code != protocol.OK):
                                    if (ResNotifyMotorPosition_message.code == protocol.CODE_STEP_MOTOR_NEED_RESET):
                                        log.error(f"Error MOTOR need RESET >> EXIT")

                                    # Signal the ping and receive functions to stop
                                    log.error(f"Error CMD_STEP_MOTOR_RUN_TO CODE {getErrorCodeValueName(ResNotifyMotorPosition_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.WARNING, "Error CMD_STEP_MOTOR_RUN", ResNotifyMotorPosition_message.code)
                                    await asyncio.sleep(1)
                                else :
                                    log.info("CMD_STEP_MOTOR_RUN_TO OK >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "CMD_STEP_MOTOR_RUN", ResNotifyMotorPosition_message.code)

                            # CMD_STEP_MOTOR_RESET = 14003; // Motor CMD_STEP_MOTOR_RESET
                            if (WsPacket_message.cmd==protocol.CMD_STEP_MOTOR_RESET):
                                ResNotifyMotor_message = motor.ResMotor()
                                ResNotifyMotor_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_STEP_MOTOR_RESET")
                                log.debug(f"receive id data >> {ResNotifyMotor_message.id}")
                                log.debug(f"receive code data >> {ResNotifyMotor_message.code}")
                                # OK = 0; // No Error
                                if (ResNotifyMotor_message.code != protocol.OK):
                                    if (ResNotifyMotor_message.code == protocol.CODE_STEP_MOTOR_NEED_RESET):
                                        log.error(f"Error MOTOR need RESET >> EXIT")

                                    # Signal the ping and receive functions to stop
                                    log.error(f"Error CMD_STEP_MOTOR_RESET CODE {getErrorCodeValueName(ResNotifyMotor_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_STEP_MOTOR_RESET", ResNotifyMotor_message.code)
                                    await asyncio.sleep(1)
                                else :
                                    log.info("CMD_STEP_MOTOR_RESET OK >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "CMD_STEP_MOTOR_RESET", ResNotifyMotor_message.code)

                            # CMD_STEP_MOTOR_SERVICE_JOYSTICK = 14006; // Motor motion to
                            if (WsPacket_message.cmd==protocol.CMD_STEP_MOTOR_SERVICE_JOYSTICK):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_STEP_MOTOR_SERVICE_JOYSTICK")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                # OK = 0; // No Error
                                if (ComResponse_message.code != protocol.OK):
                                    if (ComResponse_message.code == protocol.CODE_STEP_MOTOR_NEED_RESET):
                                        log.error(f"Error MOTOR need RESET >> EXIT")

                                    # Signal the ping and receive functions to stop
                                    log.error(f"Error CMD_STEP_MOTOR_SERVICE_JOYSTICK CODE {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_STEP_MOTOR_SERVICE_JOYSTICK", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else :
                                    log.info("Success CMD_STEP_MOTOR_RUN OK >> EXIT")
                                    log.success("Success CMD_STEP_MOTOR_RUN")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CMD_STEP_MOTOR_SERVICE_JOYSTICK", ComResponse_message.code)

                            # CMD_STEP_MOTOR_SERVICE_JOYSTICK_STOP = 14008 (did not exist yet
                            # in the dispatcher - identified via network capture).
                            if (WsPacket_message.cmd==protocol.CMD_STEP_MOTOR_SERVICE_JOYSTICK_STOP):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_STEP_MOTOR_SERVICE_JOYSTICK_STOP")
                                log.debug(f"receive code data >> {ComResponse_message.code}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CMD_STEP_MOTOR_SERVICE_JOYSTICK_STOP CODE {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_STEP_MOTOR_SERVICE_JOYSTICK_STOP", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_STEP_MOTOR_SERVICE_JOYSTICK_STOP")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CMD_STEP_MOTOR_SERVICE_JOYSTICK_STOP", ComResponse_message.code)

                            # CMD_STEP_MOTOR_GET_POSITION = 14011; // Motor Get Position
                            if (WsPacket_message.cmd==protocol.CMD_STEP_MOTOR_GET_POSITION):
                                ResMotorPosition_message = motor.ResMotorPosition()
                                ResMotorPosition_message.ParseFromString(WsPacket_message.data)
                                self.last_motor_position[ResMotorPosition_message.id] = ResMotorPosition_message

                                log.debug("Decoding CMD_STEP_MOTOR_GET_POSITION")
                                log.info(f"receive id data >> {ResMotorPosition_message.id}")
                                log.info(f"receive code data >> {ResMotorPosition_message.code}")
                                log.info(f"receive position data >> {ResMotorPosition_message.position}")
                                log.info(f">> {getErrorCodeValueName(ResMotorPosition_message.code)}")

                                # OK = 0; // No Error
                                if (ResMotorPosition_message.code != protocol.OK):
                                    if (ResMotorPosition_message.code == protocol.CODE_STEP_MOTOR_NEED_RESET):
                                        log.error(f"Error MOTOR need RESET >> EXIT")

                                    # Signal the ping and receive functions to stop
                                    log.error(f"Error CMD_STEP_MOTOR_GET_POSITION CODE {getErrorCodeValueName(ResMotorPosition_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_STEP_MOTOR_GET_POSITION", ResMotorPosition_message.code)
                                    await asyncio.sleep(1)
                                else :
                                    log.info("Success CMD_STEP_MOTOR_GET_POSITION OK >> EXIT")
                                    log.success("Success CMD_STEP_MOTOR_GET_POSITION")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CMD_STEP_MOTOR_GET_POSITION", ResMotorPosition_message.code)

                            # CMD_CAMERA_TELE_GET_SYSTEM_WORKING_STATE = 10039; // // Get the working status of the whole machine
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_SYSTEM_WORKING_STATE):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_CAMERA_TELE_GET_SYSTEM_WORKING_STATE")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                # OK = 0; // No Error
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA_TELE_GET_SYSTEM_WORKING_STATE CODE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    if not self.InitHostReceived:
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.WARNING, "Error SLAVE MODE", ERROR_SLAVEMODE)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("Continue OK CMD_CAMERA_TELE_GET_SYSTEM_WORKING_STATE")
                                    if not self.InitHostReceived:
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.WARNING, "Error SLAVE MODE", ERROR_SLAVEMODE)

                            # CMD_CAMERA_TELE_OPEN_CAMERA = 10000; // // Open the TELE Camera
                            elif (self.command==protocol.CMD_CAMERA_TELE_OPEN_CAMERA and WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_OPEN_CAMERA):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_CAMERA_TELE_OPEN_CAMERA")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                await asyncio.sleep(1)
                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_CAMERA_TELE_OPEN_CAMERA")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_OPEN_CAMERA", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_CAMERA_TELE_OPEN_CAMERA")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Succcess CMD_CAMERA_TELE_OPEN_CAMERA", ComResponse_message.code)

                            # CMD_CAMERA_TELE_SET_PREVIEW_QUALITY = 10050 (V3, sent by
                            # perform_set_preview_quality after entering astro/photo mode).
                            # Not decoded until now -> connect_socket() was waiting 30s for
                            # nothing on every call. Generic ComResponse reply, same pattern
                            # as CMD_CAMERA_TELE_OPEN_CAMERA above.
                            elif (self.command==protocol.CMD_CAMERA_TELE_SET_PREVIEW_QUALITY and WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_SET_PREVIEW_QUALITY):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_CAMERA_TELE_SET_PREVIEW_QUALITY")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_CAMERA_TELE_SET_PREVIEW_QUALITY")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_SET_PREVIEW_QUALITY", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_CAMERA_TELE_SET_PREVIEW_QUALITY")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_CAMERA_TELE_SET_PREVIEW_QUALITY", ComResponse_message.code)

                            # CMD_PARAM_SET_EXPOSURE = 16700 / CMD_PARAM_SET_GAIN = 16701 (module
                            # MODULE_CAMERA_PARAMS, 15) - confirmed by network capture of the
                            # official app in normal photo mode (see MIGRATION_V3.md). Generic
                            # ComResponse reply, same pattern as above.
                            elif (self.command==protocol.CMD_PARAM_SET_EXPOSURE and WsPacket_message.cmd==protocol.CMD_PARAM_SET_EXPOSURE):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_PARAM_SET_EXPOSURE")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_PARAM_SET_EXPOSURE")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_PARAM_SET_EXPOSURE", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_PARAM_SET_EXPOSURE")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_PARAM_SET_EXPOSURE", ComResponse_message.code)

                            elif (self.command==protocol.CMD_PARAM_SET_GAIN and WsPacket_message.cmd==protocol.CMD_PARAM_SET_GAIN):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_PARAM_SET_GAIN")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_PARAM_SET_GAIN")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_PARAM_SET_GAIN", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_PARAM_SET_GAIN")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_PARAM_SET_GAIN", ComResponse_message.code)

                            # CMD_SYNC_SHOOTING_SCHEDULE = 16100 (MODULE_SHOOTING_SCHEDULE, 13).
                            # NEW - not yet field-confirmed by network capture. Response is
                            # ResSyncShootingSchedule (richer than plain ComResponse: also
                            # carries time_conflict_schedule_ids/can_replace), but we only
                            # surface .code here, same pattern as the ComResponse blocks above.
                            elif (self.command==protocol.CMD_SYNC_SHOOTING_SCHEDULE and WsPacket_message.cmd==protocol.CMD_SYNC_SHOOTING_SCHEDULE):
                                ResSyncShootingSchedule_message = shooting_schedule.ResSyncShootingSchedule()
                                ResSyncShootingSchedule_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_SYNC_SHOOTING_SCHEDULE")
                                log.debug(f"receive code data >> {ResSyncShootingSchedule_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ResSyncShootingSchedule_message.code)}")
                                # The reply echoes the schedule with updated_time stamped by the
                                # DEVICE clock (official-app capture, Oct 2026: equal to the send
                                # time). A large offset means the Dwarf's clock is wrong, which
                                # makes it misjudge every start/end time (e.g. -16301 for a window
                                # it thinks has already started).
                                device_now = ResSyncShootingSchedule_message.shooting_schedule.updated_time
                                if device_now:
                                    clock_offset = device_now - int(time.time())
                                    clock_msg = f"Dwarf clock offset vs this PC: {clock_offset:+d} s ({clock_offset / 3600:+.2f} h)"
                                    (log.warning if abs(clock_offset) > 120 else log.info)(clock_msg)
                                if ResSyncShootingSchedule_message.time_conflict_schedule_ids:
                                    log.warning(f"Time conflict with schedules: {list(ResSyncShootingSchedule_message.time_conflict_schedule_ids)}"
                                                f" (can_replace={ResSyncShootingSchedule_message.can_replace})")
                                log.debug(f"Sync reply >> {ResSyncShootingSchedule_message}")

                                if (ResSyncShootingSchedule_message.code != protocol.OK):
                                    log.error(f"Error CMD_SYNC_SHOOTING_SCHEDULE CODE {ResSyncShootingSchedule_message.code}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_SYNC_SHOOTING_SCHEDULE", ResSyncShootingSchedule_message.code)
                                else:
                                    log.info("OK CMD_SYNC_SHOOTING_SCHEDULE")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_SYNC_SHOOTING_SCHEDULE", ResSyncShootingSchedule_message.code)

                            # CMD_CANCEL_SHOOTING_SCHEDULE = 16101. NEW - same caveats as above.
                            elif (self.command==protocol.CMD_CANCEL_SHOOTING_SCHEDULE and WsPacket_message.cmd==protocol.CMD_CANCEL_SHOOTING_SCHEDULE):
                                ResCancelShootingSchedule_message = shooting_schedule.ResCancelShootingSchedule()
                                ResCancelShootingSchedule_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_CANCEL_SHOOTING_SCHEDULE")
                                log.debug(f"receive code data >> {ResCancelShootingSchedule_message.code}")

                                if (ResCancelShootingSchedule_message.code != protocol.OK):
                                    log.error(f"Error CMD_CANCEL_SHOOTING_SCHEDULE CODE {ResCancelShootingSchedule_message.code}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CANCEL_SHOOTING_SCHEDULE", ResCancelShootingSchedule_message.code)
                                else:
                                    log.info("OK CMD_CANCEL_SHOOTING_SCHEDULE")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_CANCEL_SHOOTING_SCHEDULE", ResCancelShootingSchedule_message.code)

                            # CMD_GET_ALL_SHOOTING_SCHEDULE = 16102. NEW - same caveats as above.
                            # Unlike the others this carries a repeated ShootingScheduleMsg list,
                            # so the whole decoded message (not just .code) is worth returning to
                            # the caller - passed through result_receive_messages as `message`.
                            elif (self.command==protocol.CMD_GET_ALL_SHOOTING_SCHEDULE and WsPacket_message.cmd==protocol.CMD_GET_ALL_SHOOTING_SCHEDULE):
                                ResGetAllShootingSchedule_message = shooting_schedule.ResGetAllShootingSchedule()
                                ResGetAllShootingSchedule_message.ParseFromString(WsPacket_message.data)
                                self.last_all_shooting_schedule = ResGetAllShootingSchedule_message

                                log.debug("Decoding CMD_GET_ALL_SHOOTING_SCHEDULE")
                                log.debug(f"receive code data >> {ResGetAllShootingSchedule_message.code}")

                                if (ResGetAllShootingSchedule_message.code != protocol.OK):
                                    log.error(f"Error CMD_GET_ALL_SHOOTING_SCHEDULE CODE {ResGetAllShootingSchedule_message.code}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_GET_ALL_SHOOTING_SCHEDULE", ResGetAllShootingSchedule_message.code)
                                else:
                                    log.info("OK CMD_GET_ALL_SHOOTING_SCHEDULE")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, ResGetAllShootingSchedule_message, ResGetAllShootingSchedule_message.code)

                            # CMD_DELETE_SHOOTING_SCHEDULE = 16108. NEW - same caveats as above.
                            elif (self.command==protocol.CMD_DELETE_SHOOTING_SCHEDULE and WsPacket_message.cmd==protocol.CMD_DELETE_SHOOTING_SCHEDULE):
                                ResDeleteShootingSchedule_message = shooting_schedule.ResDeleteShootingSchedule()
                                ResDeleteShootingSchedule_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_DELETE_SHOOTING_SCHEDULE")
                                log.debug(f"receive code data >> {ResDeleteShootingSchedule_message.code}")

                                if (ResDeleteShootingSchedule_message.code != protocol.OK):
                                    log.error(f"Error CMD_DELETE_SHOOTING_SCHEDULE CODE {ResDeleteShootingSchedule_message.code}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_DELETE_SHOOTING_SCHEDULE", ResDeleteShootingSchedule_message.code)
                                else:
                                    log.info("OK CMD_DELETE_SHOOTING_SCHEDULE")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_DELETE_SHOOTING_SCHEDULE", ResDeleteShootingSchedule_message.code)

                            # CMD_PARAM_SET_WB = 16702 (not named in the dwarfAlp proto,
                            # sequential position + ReqSetWb structure confirmed by network
                            # capture - see MIGRATION_V3.md).
                            elif (self.command==16702 and WsPacket_message.cmd==16702):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_PARAM_SET_WB")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_PARAM_SET_WB")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_PARAM_SET_WB", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_PARAM_SET_WB")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_PARAM_SET_WB", ComResponse_message.code)

                            # CMD_PARAM_SET_GENERAL_INT_PARAM = 16703 (brightness, contrast,
                            # saturation, hue, sharpness, burst/timelapse settings).
                            elif (self.command==protocol.CMD_PARAM_SET_GENERAL_INT_PARAM and WsPacket_message.cmd==protocol.CMD_PARAM_SET_GENERAL_INT_PARAM):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_PARAM_SET_GENERAL_INT_PARAM")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_PARAM_SET_GENERAL_INT_PARAM")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_PARAM_SET_GENERAL_INT_PARAM", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_PARAM_SET_GENERAL_INT_PARAM")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_PARAM_SET_GENERAL_INT_PARAM", ComResponse_message.code)

                            # Fallback for CMD_PARAM_SET_GENERAL_INT_PARAM
                            # (user-confirmed Sep 2026, real Dwarf 2 test:
                            # request timed out at 150s - D3/Mini's own
                            # firmware DOES send the dedicated cmd=16703
                            # response the branch above waits for, but D2's
                            # firmware apparently never does for at least
                            # the IR filter param - it only ever broadcasts
                            # the SAME "push" CMD_NOTIFY_GENERAL_INT_PARAM
                            # (15264) this whole module already treats as
                            # its read-side mechanism, see that handler's
                            # own module docstring). Accepting this
                            # notification as ALSO satisfying a pending
                            # SET wait is safe here specifically because
                            # only one command is ever in flight system-
                            # wide (the command-slot mechanism, astro_
                            # dwarf_session's own connection_health.py) -
                            # self.command==CMD_PARAM_SET_GENERAL_INT_PARAM
                            # means WE are the only possible source of any
                            # param change arriving right now.
                            #
                            # Gated to device_id == 1 (user-corrected Sep
                            # 2026: D3's own device_id is 2, NOT 4 as
                            # first assumed - Mini's is 4, D2's is 1).
                            # WsPacket_message.device_id is the RESPONDING
                            # device's own generation marker - unrelated
                            # to the 4 we always SEND on outgoing requests
                            # (see this file's own "device_id = 4  # V3
                            # (Dwarf 3 / Dwarf mini)" comment, a fixed
                            # client-side protocol-version claim, not
                            # per-model, and misleadingly named given D3
                            # itself replies with 2, not 4). Confirmed
                            # only for D2 (device_id=1) so far - D3
                            # (device_id=2) and Mini (device_id=4) both
                            # correctly send the direct cmd=16703 response,
                            # and without this exact-match gate (a looser
                            # "!= 4" would have wrongly also caught D3's
                            # device_id=2) they'd have this notification
                            # resolve the wait FIRST every time (it tends
                            # to arrive before the direct response),
                            # causing a harmless but confusing double
                            # resolution (observed live on D3: both fire,
                            # no error either time, but only D2 actually
                            # NEEDS this fallback at all).
                            elif (self.command==protocol.CMD_PARAM_SET_GENERAL_INT_PARAM and WsPacket_message.cmd==protocol.CMD_NOTIFY_GENERAL_INT_PARAM and WsPacket_message.device_id == 1):
                                GeneralIntParam_message = notify.GeneralIntParam()
                                GeneralIntParam_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_NOTIFY_GENERAL_INT_PARAM (as SET fallback)")
                                log.debug(f"receive param_id >> {hex(GeneralIntParam_message.param_id)}")
                                log.debug(f"receive mode >> {GeneralIntParam_message.mode}")
                                log.debug(f"receive value >> {GeneralIntParam_message.value}")
                                self.cameraParamsDwarf[GeneralIntParam_message.param_id] = {
                                    "mode": GeneralIntParam_message.mode,
                                    "value": GeneralIntParam_message.value,
                                }
                                log.info(f"OK CMD_PARAM_SET_GENERAL_INT_PARAM (via push notification fallback, device_id={WsPacket_message.device_id})")
                                await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_PARAM_SET_GENERAL_INT_PARAM (notification fallback)", protocol.OK)

                            # CMD_PARAM_SET_GENERAL_BOOL_PARAMS = 16705 (NOT CONFIRMED by network
                            # capture - inferred from sequential position in param.proto, see
                            # dwarf_utils.py). Generic ComResponse reply as a precaution, same
                            # pattern as the other CAMERA_PARAMS module commands.
                            elif (self.command==16705 and WsPacket_message.cmd==16705):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_PARAM_SET_GENERAL_BOOL_PARAMS")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_PARAM_SET_GENERAL_BOOL_PARAMS")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_PARAM_SET_GENERAL_BOOL_PARAMS", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_PARAM_SET_GENERAL_BOOL_PARAMS")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_PARAM_SET_GENERAL_BOOL_PARAMS", ComResponse_message.code)

                            # CMD_FOCUS_AUTO_FOCUS = 15000, module MODULE_FOCUS (8).
                            elif (self.command==protocol.CMD_FOCUS_AUTO_FOCUS and WsPacket_message.cmd==protocol.CMD_FOCUS_AUTO_FOCUS):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_FOCUS_AUTO_FOCUS")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_FOCUS_AUTO_FOCUS")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_FOCUS_AUTO_FOCUS", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_FOCUS_AUTO_FOCUS")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_FOCUS_AUTO_FOCUS", ComResponse_message.code)

                            # CMD_CAMERA_TELE_STOP_BURST/STOP_RECORD/STOP_TIMELAPSE_PHOTO - generic
                            # ComResponse replies (did not exist yet in the dispatcher).
                            elif (self.command==10004 and WsPacket_message.cmd==10004):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_STOP_BURST")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_CAMERA_TELE_STOP_BURST")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_STOP_BURST", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_CAMERA_TELE_STOP_BURST")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_CAMERA_TELE_STOP_BURST", ComResponse_message.code)

                            elif (self.command==protocol.CMD_CAMERA_TELE_STOP_RECORD and WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_STOP_RECORD):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_STOP_RECORD")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_CAMERA_TELE_STOP_RECORD")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_STOP_RECORD", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_CAMERA_TELE_STOP_RECORD")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_CAMERA_TELE_STOP_RECORD", ComResponse_message.code)

                            elif (self.command==protocol.CMD_CAMERA_TELE_STOP_TIMELAPSE_PHOTO and WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_STOP_TIMELAPSE_PHOTO):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_STOP_TIMELAPSE_PHOTO")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_CAMERA_TELE_STOP_TIMELAPSE_PHOTO")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_STOP_TIMELAPSE_PHOTO", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_CAMERA_TELE_STOP_TIMELAPSE_PHOTO")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success CMD_CAMERA_TELE_STOP_TIMELAPSE_PHOTO", ComResponse_message.code)

                            # CMD_CAMERA_TELE_OPEN_CAMERA = 10000; // // Open the TELE Camera
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_OPEN_CAMERA):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_CAMERA_TELE_OPEN_CAMERA")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                # OK = 0; // No Error
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error GET_CAMERA_TELE_OPEN_CAMERA {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_OPEN_CAMERA", ComResponse_message.code)
                                else:
                                    log.info("Continue OK CMD_CAMERA_TELE_OPEN_CAMERA")

                            # CMD_CAMERA_WIDE_OPEN_CAMERA = 12000; // // Open the Wide Camera
                            elif (self.command==protocol.CMD_CAMERA_WIDE_OPEN_CAMERA and WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_OPEN_CAMERA):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_CAMERA_WIDE_OPEN_CAMERA")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                await asyncio.sleep(1)
                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_CAMERA_WIDE_OPEN_CAMERA")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_WIDE_OPEN_CAMERA", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_CAMERA_WIDE_OPEN_CAMERA")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Succcess CMD_CAMERA_WIDE_OPEN_CAMERA", ComResponse_message.code)

                            # CMD_CAMERA_WIDE_OPEN_CAMERA = 12000; // // Open the Wide Camera
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_OPEN_CAMERA):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_CAMERA_WIDE_OPEN_CAMERA")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                # OK = 0; // No Error
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error GET_CAMERA_WIDE_OPEN_CAMERA {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_WIDE_OPEN_CAMERA", ComResponse_message.code)
                                else:
                                    log.info("Continue OK CMD_CAMERA_WIDE_OPEN_CAMERA")

                            # CMD_FOCUS_START_ASTRO_AUTO_FOCUS = 15004; // Start astronomical autofocus
                            elif (WsPacket_message.cmd==protocol.CMD_FOCUS_START_ASTRO_AUTO_FOCUS):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_FOCUS_START_ASTRO_AUTO_FOCUS")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                await asyncio.sleep(1)
                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_FOCUS_START_ASTRO_AUTO_FOCUS")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_FOCUS_START_ASTRO_AUTO_FOCUS", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_FOCUS_START_ASTRO_AUTO_FOCUS")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CMD_FOCUS_START_ASTRO_AUTO_FOCUS", ComResponse_message.code)
                            # CMD_FOCUS_STOP_ASTRO_AUTO_FOCUS = 15005; // Stop Capture
                            elif (WsPacket_message.cmd==protocol.CMD_FOCUS_STOP_ASTRO_AUTO_FOCUS):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_FOCUS_STOP_ASTRO_AUTO_FOCUS")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                await asyncio.sleep(1)
                                if (ComResponse_message.code != protocol.OK):
                                    log.error("Error CMD_FOCUS_STOP_ASTRO_AUTO_FOCUS")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_FOCUS_STOP_ASTRO_AUTO_FOCUS", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_FOCUS_STOP_ASTRO_AUTO_FOCUS")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CMD_FOCUS_STOP_ASTRO_AUTO_FOCUS", ComResponse_message.code)
                            # CMD_CAMERA_TELE_PHOTOGRAPH = 10002; // //  Take photos
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_PHOTOGRAPH):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_CAMERA_TELE_PHOTOGRAPH")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                # OK = 0; // No Error
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CMD_CAMERA_TELE_PHOTOGRAPH {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_PHOTOGRAPH", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("Continue OK CMD_CAMERA_TELE_PHOTOGRAPH")

                            # CMD_CAMERA_TELE_PHOTOGRAPH = 10002; // //  End Take photos
                            elif (self.command==protocol.CMD_CAMERA_TELE_PHOTOGRAPH and WsPacket_message.cmd==protocol.CMD_NOTIFY_TELE_FUNCTION_STATE):
    
                                ResNotifyCamFunctionState_message = notify.PhotoState()
                                ResNotifyCamFunctionState_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_TELE_FUNCTION_STATE")
                                log.debug(f"receive notification data >> {ResNotifyCamFunctionState_message.state}")
                                log.debug(f">> {getAstroStateName(ResNotifyCamFunctionState_message.state)}")

                                # ASTRO_STATE_IDLE = 0; // Idle => End
                                if (ResNotifyCamFunctionState_message.state == notify.ASTRO_STATE_IDLE):
                                    log.info("Success TAKE PHOTO OK >> EXIT")
                                    log.success("Success TAKE PHOTO")

                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK  TAKE PHOTO", ResNotifyCamFunctionState_message.state)
                                    await asyncio.sleep(1)
                                elif (ResNotifyCamFunctionState_message.state == notify.ASTRO_STATE_RUNNING):
                                    log.info("Starting CMD_CAMERA_TELE_PHOTOGRAPH")
                                else:
                                    log.error("Error CMD_CAMERA_TELE_PHOTOGRAPH PROCESS STOP}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_PHOTOGRAPH PROCESS STOP", ResNotifyCamFunctionState_message.state)
                                    await asyncio.sleep(1)

                            # V3: actual end of a TELE shot (photo/burst/video/
                            # timelapse), confirmed by network capture of the official app.
                            # Replaces CMD_NOTIFY_TELE_FUNCTION_STATE above, which is no
                            # longer emitted by the V3 firmware for these techniques.
                            elif (self.command==protocol.CMD_CAMERA_TELE_PHOTOGRAPH and WsPacket_message.cmd==protocol.CMD_NOTIFY_PHOTO_STATE):
                                PhotoState_message = notify.PhotoState()
                                PhotoState_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_PHOTO_STATE")
                                log.debug(f"receive notification state >> {PhotoState_message.state}")
                                log.debug(f"receive notification camera_type >> {PhotoState_message.camera_type}")

                                if (PhotoState_message.state == notify.OPERATION_STATE_IDLE):
                                    log.info("Success TAKE PHOTO OK >> EXIT")
                                    log.success("Success TAKE PHOTO")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK TAKE PHOTO", PhotoState_message.state)
                                    await asyncio.sleep(1)
                                elif (PhotoState_message.state == notify.OPERATION_STATE_RUNNING):
                                    log.info("Starting CMD_CAMERA_TELE_PHOTOGRAPH")
                                else:
                                    log.error("Error CMD_CAMERA_TELE_PHOTOGRAPH PROCESS STOP")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_PHOTOGRAPH PROCESS STOP", PhotoState_message.state)
                                    await asyncio.sleep(1)

                            # V3: end of a burst, same pattern as PHOTO_STATE.
                            elif (self.command==protocol.CMD_CAMERA_TELE_BURST and WsPacket_message.cmd==protocol.CMD_NOTIFY_BURST_STATE):
                                BurstState_message = notify.BurstState()
                                BurstState_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_BURST_STATE")
                                log.debug(f"receive notification state >> {BurstState_message.state}")

                                if (BurstState_message.state == notify.OPERATION_STATE_IDLE):
                                    log.info("Success BURST OK >> EXIT")
                                    log.success("Success BURST")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK BURST", BurstState_message.state)
                                    await asyncio.sleep(1)
                                elif (BurstState_message.state == notify.OPERATION_STATE_RUNNING):
                                    log.info("Starting CMD_CAMERA_TELE_BURST")
                                else:
                                    log.error("Error CMD_CAMERA_TELE_BURST PROCESS STOP")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_BURST PROCESS STOP", BurstState_message.state)
                                    await asyncio.sleep(1)

                            # V3: end of a video recording, same pattern as PHOTO_STATE.
                            elif (self.command==protocol.CMD_CAMERA_TELE_START_RECORD and WsPacket_message.cmd==protocol.CMD_NOTIFY_RECORD_STATE):
                                RecordState_message = notify.RecordState()
                                RecordState_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_RECORD_STATE")
                                log.debug(f"receive notification state >> {RecordState_message.state}")

                                if (RecordState_message.state == notify.OPERATION_STATE_IDLE):
                                    log.info("Success RECORD OK >> EXIT")
                                    log.success("Success RECORD")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK RECORD", RecordState_message.state)
                                    await asyncio.sleep(1)
                                elif (RecordState_message.state == notify.OPERATION_STATE_RUNNING):
                                    log.info("Starting CMD_CAMERA_TELE_START_RECORD")
                                else:
                                    log.error("Error CMD_CAMERA_TELE_START_RECORD PROCESS STOP")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_START_RECORD PROCESS STOP", RecordState_message.state)
                                    await asyncio.sleep(1)

                            # V3: end of a timelapse, same pattern as PHOTO_STATE.
                            elif (self.command==protocol.CMD_CAMERA_TELE_START_TIMELAPSE_PHOTO and WsPacket_message.cmd==protocol.CMD_NOTIFY_TIMELAPSE_STATE):
                                TimeLapseState_message = notify.TimeLapseState()
                                TimeLapseState_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_TIMELAPSE_STATE")
                                log.debug(f"receive notification state >> {TimeLapseState_message.state}")

                                if (TimeLapseState_message.state == notify.OPERATION_STATE_IDLE):
                                    log.info("Success TIMELAPSE OK >> EXIT")
                                    log.success("Success TIMELAPSE")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK TIMELAPSE", TimeLapseState_message.state)
                                    await asyncio.sleep(1)
                                elif (TimeLapseState_message.state == notify.OPERATION_STATE_RUNNING):
                                    log.info("Starting CMD_CAMERA_TELE_START_TIMELAPSE_PHOTO")
                                else:
                                    log.error("Error CMD_CAMERA_TELE_START_TIMELAPSE_PHOTO PROCESS STOP")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_TELE_START_TIMELAPSE_PHOTO PROCESS STOP", TimeLapseState_message.state)
                                    await asyncio.sleep(1)

                            # CMD_CAMERA_WIDE_PHOTOGRAPH = 12022; // //  Take photos
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_PHOTOGRAPH):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_CAMERA_WIDE_PHOTOGRAPH")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                # OK = 0; // No Error
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CMD_CAMERA_WIDE_PHOTOGRAPH {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_WIDE_PHOTOGRAPH", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("Continue OK CMD_CAMERA_WIDE_PHOTOGRAPH")

                            # CMD_CAMERA_WIDE_PHOTOGRAPH = 12022; // //  End Take photos
                            elif (self.command==protocol.CMD_CAMERA_WIDE_PHOTOGRAPH and WsPacket_message.cmd==protocol.CMD_NOTIFY_PHOTO_STATE):
    
                                ResNotifyCamFunctionState_message = notify.PhotoState()
                                ResNotifyCamFunctionState_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_PHOTO_STATE")
                                log.debug(f"receive notification data >> {ResNotifyCamFunctionState_message.state}")
                                log.debug(f">> {getAstroStateName(ResNotifyCamFunctionState_message.state)}")

                                # ASTRO_STATE_IDLE = 0; // Idle => End
                                if (ResNotifyCamFunctionState_message.state == notify.ASTRO_STATE_IDLE):
                                    log.info("Success TAKE WIDE PHOTO OK >> EXIT")
                                    log.success("Success TAKE WIDE PHOTO")

                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK  TAKE WIDE PHOTO", ResNotifyCamFunctionState_message.state)
                                    await asyncio.sleep(1)
                                elif (ResNotifyCamFunctionState_message.state == notify.ASTRO_STATE_RUNNING):
                                    log.info("Starting CMD_CAMERA_WIDE_PHOTOGRAPH")
                                else:
                                    log.error("Error CMD_CAMERA_WIDE_PHOTOGRAPH PROCESS STOP}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_CAMERA_WIDE_PHOTOGRAPH PROCESS STOP", ResNotifyCamFunctionState_message.state)
                                    await asyncio.sleep(1)

                            # CMD_NOTIFY_STATE_ASTRO_CALIBRATION = 15210; // Astronomical calibration status
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_STATE_ASTRO_CALIBRATION):
                                ResNotifyStateAstroCalibration_message = notify.AstroCalibrationState()
                                ResNotifyStateAstroCalibration_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_STATE_ASTRO_CALIBRATION")
                                log.debug(f"receive notification data >> {ResNotifyStateAstroCalibration_message.state}")
                                log.debug(f">> {getAstroStateName(ResNotifyStateAstroCalibration_message.state)}")
                                log.debug(f"receive notification times >> {ResNotifyStateAstroCalibration_message.plate_solving_times}")

                                # ASTRO_STATE_IDLE = 0; // Idle state Only when Success or Previous Error
                                if (ResNotifyStateAstroCalibration_message.state == notify.ASTRO_STATE_IDLE):
                                    if (self.stopcalibration):
                                        log.error("Error CALIBRATION CODE_ASTRO_CALIBRATION_FAILED")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CODE_ASTRO_CALIBRATION_FAILED", protocol.CODE_ASTRO_CALIBRATION_FAILED)
                                        await asyncio.sleep(1)
                                    else :
                                        log.info("Success ASTRO CALIBRATION OK >> EXIT")
                                        log.success("Success ASTRO CALIBRATION")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO CALIBRATION", 0)
                                else:
                                    log.info("Continue Decoding CMD_NOTIFY_STATE_ASTRO_CALIBRATION")
                                    log.info(f"CALIBRATION: Phase #{ResNotifyStateAstroCalibration_message.plate_solving_times} State:{getAstroStateName(ResNotifyStateAstroCalibration_message.state)}")
                                    # send a notification
                                    message = f"CALIBRATION: Phase #{ResNotifyStateAstroCalibration_message.plate_solving_times} State:{getAstroStateName(ResNotifyStateAstroCalibration_message.state)}"
                                    await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)

                            # CMD_NOTIFY_STATE_ASTRO_GOTO = 15211; // Astronomical GOTO status
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_STATE_ASTRO_GOTO):
                                ResNotifyStateAstroGoto_message = notify.AstroGotoState()
                                ResNotifyStateAstroGoto_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_STATE_ASTRO_GOTO")
                                log.debug(f"receive notification data >> {ResNotifyStateAstroGoto_message.state}")
                                log.debug(f">> {getAstroStateName(ResNotifyStateAstroGoto_message.state)}")
                                # send a notification
                                message = f"GOTO: State:{getAstroStateName(ResNotifyStateAstroGoto_message.state)}"
                                await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)

                            # CMD_NOTIFY_STATE_ASTRO_TRACKING = 15212; // Astronomical tracking status
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_STATE_ASTRO_TRACKING):
                                ResNotifyStateAstroGoto_message = notify.AstroTrackingState()
                                ResNotifyStateAstroGoto_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_STATE_ASTRO_TRACKING")
                                log.debug(f"receive notification data >> {ResNotifyStateAstroGoto_message.state}")
                                log.debug(f">> {getAstroStateName(ResNotifyStateAstroGoto_message.state)}")
                                log.debug(f"receive notification target_name >> {ResNotifyStateAstroGoto_message.target_name}")
                                if ResNotifyStateAstroGoto_message.target_name:
                                    self.currentTargetName = ResNotifyStateAstroGoto_message.target_name

                                # ASTRO_STATE_RUNNING = 1; // Running 
                                # Can be sending during CMD_CAMERA_TELE_GET_SYSTEM_WORKING_STATE
                                # DSO or STELLAR
                                if ((self.command == protocol.CMD_ASTRO_START_GOTO_DSO) and ResNotifyStateAstroGoto_message.state == notify.ASTRO_STATE_RUNNING and ResNotifyStateAstroGoto_message.target_name == self.target_name):
                                    log.debug("ASTRO GOTO : SAME CMD AND TARGET")
                                    log.debug("ASTRO GOTO OK TRACKING >> EXIT")
                                    log.info("Success ASTRO DSO GOTO TRACKING START")
                                    log.success("Success ASTRO DSO GOTO TRACKING START")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK  ASTRO DSO GOTO TRACKING START", 0)
                                    await asyncio.sleep(1)

                                if ((self.command == protocol.CMD_ASTRO_START_GOTO_SOLAR_SYSTEM) and ResNotifyStateAstroGoto_message.state == notify.ASTRO_STATE_RUNNING and ResNotifyStateAstroGoto_message.target_name == self.target_name):
                                    log.debug("ASTRO GOTO : SAME CMD AND TARGET")
                                    log.debug("ASTRO GOTO OK TRACKING >> EXIT")
                                    log.info("Success ASTRO SOLAR GOTO TRACKING START")
                                    log.success("Success ASTRO SOLAR GOTO TRACKING START")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK  ASTRO SOLAR GOTO TRACKING START", 0)
                                    await asyncio.sleep(1)

                                # ASTRO_STATE_STOPPED = 3; // Stopped 
                                # Can be sending during CMD_ASTRO_STOP_GOTO
                                if ((self.command == protocol.CMD_ASTRO_STOP_GOTO) and ResNotifyStateAstroGoto_message.state == notify.ASTRO_STATE_STOPPED):
                                    log.debug("ASTRO GOTO STOP TRACKING >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK  ASTRO STOP GOTO", 0)
                                    await asyncio.sleep(1)

                            # CMD_ASTRO_START_CALIBRATION = 11000; // Start calibration
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_START_CALIBRATION):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_START_CALIBRATION")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                # CODE_ASTRO_CALIBRATION_FAILED = -11504; // Calibration failed
                                if (ComResponse_message.code == -11504):
                                    log.error("Error CALIBRATION >> EXIT")
                                    self.stopcalibration = True

                                # CODE_ASTRO_FUNCTION_BUSY = -11501; // Calibration failed
                                if (ComResponse_message.code == -11501):
                                    log.error("Error CALIBRATION BUSY >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CODE_ASTRO_CALIBRATION_FAILED", protocol.CODE_ASTRO_CALIBRATION_FAILED)
                                    await asyncio.sleep(1)
                                    self.stopcalibration = True

                                # CODE_ASTRO_PLATE_SOLVING_FAILED = -11500; // Plate Solving failed
                                if (ComResponse_message.code == -11500):
                                    log.info("Continue Decoding CMD_ASTRO_START_CALIBRATION")
                                    message = "CALIBRATION: Error Plate solving"
                                    await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)

                            # CMD_ASTRO_STOP_CALIBRATION = 11001; // Stop Calibration
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_STOP_CALIBRATION):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_STOP_CALIBRATION")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                # CODE_ASTRO_CALIBRATION_FAILED = -11504; // Calibration failed
                                if (ComResponse_message.code == -11504):
                                    log.error("Error CALIBRATION >> EXIT")
                                    self.stopcalibration = True

                                else:
                                    log.info("OK CMD_ASTRO_STOP_CALIBRATION")
                                    log.success("Success CMD_ASTRO_STOP_CALIBRATION")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Succcess CMD_ASTRO_STOP_CALIBRATION", ComResponse_message.code)
                                    self.stopcalibration = True

                            # CMD_SYSTEM_SET_TIME = 13000; // Set the system time
                            elif (WsPacket_message.cmd==protocol.CMD_SYSTEM_SET_TIME):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_SYSTEM_SET_TIME")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code == protocol.CODE_SYSTEM_SET_TIME_FAILED):
                                    log.error("Error CMD_SYSTEM_SET_TIME")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_SYSTEM_SET_TIME", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_SYSTEM_SET_TIME")
                                    log.success("Success CMD_SYSTEM_SET_TIME")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Succcess CMD_SYSTEM_SET_TIME", ComResponse_message.code)

                            # CMD_SYSTEM_SET_TIME_ZONE = 13001; // Set the time zone
                            elif (WsPacket_message.cmd==protocol.CMD_SYSTEM_SET_TIME_ZONE):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_SYSTEM_SET_TIME_ZONE")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code == protocol.CODE_SYSTEM_SET_TIMEZONE_FAILED):
                                    log.error("Error CMD_SYSTEM_SET_TIME_ZONE")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_SYSTEM_SET_TIME_ZONE", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_SYSTEM_SET_TIME_ZONE")
                                    log.success("Success CMD_SYSTEM_SET_TIME_ZONE")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Succcess CMD_SYSTEM_SET_TIME_ZONE", ComResponse_message.code)

                            #  CMD_SYSTEM_SET_LOCATION = 13010; // Set the location
                            elif (WsPacket_message.cmd==protocol.CMD_SYSTEM_SET_LOCATION):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_SYSTEM_SET_LOCATION")
                                log.debug(f"receive code data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CMD_SYSTEM_SET_LOCATION {ComResponse_message.code} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_SYSTEM_SET_LOCATION", ComResponse_message.code)
                                else:
                                    log.info("OK CMD_SYSTEM_SET_LOCATION")
                                    log.success("Success CMD_SYSTEM_SET_LOCATION")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Succcess CMD_SYSTEM_SET_LOCATION", ComResponse_message.code)

                            # CMD_ASTRO_START_GOTO_DSO = 11002; // Start GOTO Deep Space Object
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_START_GOTO_DSO):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_START_GOTO_DSO")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error GOTO {ComResponse_message.code} >> EXIT")
                                    if (ComResponse_message.code == protocol.CODE_ASTRO_GOTO_FAILED):
                                        log.error("Error GOTO CODE_ASTRO_GOTO_FAILED")
                                    elif (ComResponse_message.code == protocol.CODE_STEP_MOTOR_LIMIT_POSITION_WARNING):
                                        log.error("Error GOTO CODE_STEP_MOTOR_LIMIT_POSITION_WARNING")
                                    elif (ComResponse_message.code == protocol.CODE_STEP_MOTOR_LIMIT_POSITION_HIT):
                                        log.error("Error GOTO CODE_STEP_MOTOR_LIMIT_POSITION_HITTED")
                                    else:
                                        log.error(f"Error GOTO CODE {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CODE_ASTRO_GOTO_FAILED", ComResponse_message.code)
                                    await asyncio.sleep(1)
                            # CMD_ASTRO_START_GOTO_SOLAR_SYSTEM = 11003; // Start GOTO SOLAR SYSTEM Object
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_START_GOTO_SOLAR_SYSTEM):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_START_GOTO_SOLAR_SYSTEM")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error GOTO {ComResponse_message.code} >> EXIT")
                                    if (ComResponse_message.code == protocol.CODE_ASTRO_GOTO_FAILED):
                                        log.error("Error GOTO CODE_ASTRO_GOTO_FAILED")
                                    elif (ComResponse_message.code == protocol.CODE_STEP_MOTOR_LIMIT_POSITION_WARNING):
                                        log.error("Error GOTO CODE_STEP_MOTOR_LIMIT_POSITION_WARNING")
                                    elif (ComResponse_message.code == protocol.CODE_STEP_MOTOR_LIMIT_POSITION_HIT):
                                        log.error("Error GOTO CODE_STEP_MOTOR_LIMIT_POSITION_HITTED")
                                    else:
                                        log.error(f"Error GOTO CODE {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CODE_ASTRO_GOTO_FAILED", ComResponse_message.code)
                                    await asyncio.sleep(1)
                            # CMD_ASTRO_STOP_GOTO = 11004; // Stop GOTO
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_STOP_GOTO):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_STOP_GOTO")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error STOP GOTO CODE {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_ASTRO_STOP_GOTO", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("OK CMD_ASTRO_STOP_GOTO")
                                    log.success("Success CMD_ASTRO_STOP_GOTO")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Succcess CMD_ASTRO_STOP_GOTO", ComResponse_message.code)
                            # CMD_ASTRO_START_CAPTURE_RAW_LIVE_STACKING = 11005; // Start Capture
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_START_CAPTURE_RAW_LIVE_STACKING):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_START_CAPTURE_RAW_LIVE_STACKING")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code == protocol.CODE_ASTRO_NEED_GOTO):
                                    log.warning("START_CAPTURE : ASTRO_NEED_GOTO message receive")
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_OVEREXPOSURE_WARNING):
                                    # Field-confirmed (Aug 2026): despite its error-looking response
                                    # code, this is genuinely just a warning - the device continues
                                    # stacking normally afterward (current_count/stacked_count keep
                                    # incrementing). Previously fell through to the generic "!= OK"
                                    # catch-all below and incorrectly aborted the whole session.
                                    #
                                    # BUG FIX (Sep 2026, user-confirmed via real hardware): this branch
                                    # never called result_receive_messages() at all, so the caller
                                    # waiting on self.result_queue.get() (connect_socket_session(),
                                    # gb_timeout=150s) never got ANY answer for this request and simply
                                    # blocked for the full 150s before giving up - accepting the
                                    # response as if it were OK, per the user's own diagnosis, fixes this.
                                    log.warning("START_CAPTURE : CODE_ASTRO_OVEREXPOSURE_WARNING message receive (non-blocking, capture continues)")
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_DARK_TEMP_MISMATCH) or (ComResponse_message.code == protocol.CODE_ASTRO_DARK_NOT_FOUND):
                                    # User-requested (Sep 2026): treat this as non-blocking -
                                    # a dark-frame temperature mismatch affects noise-reduction
                                    # quality, not whether the capture itself can proceed.
                                    # Ignore and continue the session rather than aborting it.
                                    #
                                    # BUG FIX (Sep 2026, user-confirmed via real hardware): this branch
                                    # never called result_receive_messages() at all, so the caller
                                    # waiting on self.result_queue.get() (connect_socket_session(),
                                    # gb_timeout=150s) never got ANY answer for this request and simply
                                    # blocked for the full 150s before giving up - accepting the
                                    # response as if it were OK, per the user's own diagnosis, fixes this.
                                    log.warning(f"START_CAPTURE : {getErrorCodeValueName(ComResponse_message.code)} message receive (non-blocking, capture continues)")
                                    # Protocol clarification (Sep 2026, user-confirmed): the REAL "session
                                    # started" confirmation is a SEPARATE notification
                                    # (CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING), not this direct command
                                    # response - this response is normally just used to set the flag below
                                    # and otherwise ignored, since that notification is what actually
                                    # unblocks the caller waiting on self.result_queue. This specific code can
                                    # still arrive LATER during an already-running session too (e.g. an
                                    # overexposure warning at dawn as ambient light increases) - only inject an
                                    # OK result here if takePhotoStarted is still False, i.e. this really is the
                                    # (blocking) response to the INITIAL start attempt with nothing else
                                    # coming to unblock it; if it is already True, the original wait was
                                    # already resolved by that earlier notification, and injecting a result
                                    # now would just be a stray, unconsumed queue entry.
                                    if not self.takePhotoStarted:
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success START_CAPTURE (dark temp mismatch ignored)", protocol.OK)
                                        self.needsContinueShooting = True
                                        self.needsContinueShootingPhoto = True
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_FUNCTION_BUSY):
                                    log.warning("START_CAPTURE : CODE_ASTRO_FUNCTION_BUSY message receive")
                                    if (self.takePhotoStarted):
                                        log.notice(f"CAPTURE IN PROGRESS Continue ...")
                                    else:
                                        log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                        await asyncio.sleep(1)
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_NEED_ADJUST_SHOOT_PARAM):
                                    log.warning("START_CAPTURE : CODE_ASTRO_NEED_ADJUST_SHOOT_PARAM message receive")
                                    if (self.takePhotoStarted):
                                        log.notice(f"CAPTURE IN PROGRESS Continue ...")
                                    else:
                                        log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                        await asyncio.sleep(1)
                                elif (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    self.takePhotoStarted = True
                            # CMD_ASTRO_START_WIDE_CAPTURE_LIVE_STACKING = 11016; // Start WIDE Capture
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_START_WIDE_CAPTURE_LIVE_STACKING):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_START_WIDE_CAPTURE_LIVE_STACKING")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code == protocol.CODE_ASTRO_NEED_GOTO):
                                    log.warning("START_CAPTURE : ASTRO_NEED_GOTO message receive")
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_OVEREXPOSURE_WARNING):
                                    # Same fix as the tele branch above - field-confirmed non-blocking.
                                    # BUG FIX (Sep 2026): also needs result_receive_messages() - see
                                    # the tele branch's own note on why omitting it caused a 150s hang.
                                    log.warning("START_CAPTURE : CODE_ASTRO_OVEREXPOSURE_WARNING message receive (non-blocking, capture continues)")
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_DARK_TEMP_MISMATCH) or (ComResponse_message.code == protocol.CODE_ASTRO_DARK_NOT_FOUND):
                                    # User-requested (Sep 2026): treat this as non-blocking -
                                    # a dark-frame temperature mismatch affects noise-reduction
                                    # quality, not whether the capture itself can proceed.
                                    # Ignore and continue the session rather than aborting it.
                                    # BUG FIX (Sep 2026): also needs result_receive_messages() - see
                                    # the tele branch's own note on why omitting it caused a 150s hang.
                                    log.warning(f"START_CAPTURE : {getErrorCodeValueName(ComResponse_message.code)} message receive (non-blocking, capture continues)")
                                    # Protocol clarification (Sep 2026, user-confirmed): the REAL "session
                                    # started" confirmation is a SEPARATE notification
                                    # (CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING), not this direct command
                                    # response - this response is normally just used to set the flag below
                                    # and otherwise ignored, since that notification is what actually
                                    # unblocks the caller waiting on self.result_queue. This specific code can
                                    # still arrive LATER during an already-running session too (e.g. an
                                    # overexposure warning at dawn as ambient light increases) - only inject an
                                    # OK result here if takeWidePhotoStarted is still False, i.e. this really is the
                                    # (blocking) response to the INITIAL start attempt with nothing else
                                    # coming to unblock it; if it is already True, the original wait was
                                    # already resolved by that earlier notification, and injecting a result
                                    # now would just be a stray, unconsumed queue entry.
                                    if not self.takeWidePhotoStarted:
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success START_CAPTURE (dark temp mismatch ignored)", protocol.OK)
                                        self.needsContinueShooting = True
                                        self.needsContinueShootingWide = True
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_FUNCTION_BUSY):
                                    log.warning("START_CAPTURE : CODE_ASTRO_FUNCTION_BUSY message receive")
                                    if (self.takeWidePhotoStarted):
                                        log.notice(f"CAPTURE IN PROGRESS Continue ...")
                                    else:
                                        log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                        await asyncio.sleep(1)
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_NEED_ADJUST_SHOOT_PARAM):
                                    log.warning("START_CAPTURE : CODE_ASTRO_NEED_ADJUST_SHOOT_PARAM message receive")
                                    if (self.takeWidePhotoStarted):
                                        log.notice(f"CAPTURE IN PROGRESS Continue ...")
                                    else:
                                        log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                        await asyncio.sleep(1)
                                elif (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    self.takeWidePhotoStarted = True
                            # CMD_ASTRO_START_CAPTURE_RAW_LIVE_STACKING = 11005; // Start Capture
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_START_CAPTURE_RAW_LIVE_STACKING):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_START_CAPTURE_RAW_LIVE_STACKING")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code == protocol.CODE_ASTRO_NEED_GOTO):
                                    log.warning("START_CAPTURE : ASTRO_NEED_GOTO message receive")
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_OVEREXPOSURE_WARNING):
                                    # Field-confirmed (Aug 2026): despite its error-looking response
                                    # code, this is genuinely just a warning - the device continues
                                    # stacking normally afterward (current_count/stacked_count keep
                                    # incrementing). Previously fell through to the generic "!= OK"
                                    # catch-all below and incorrectly aborted the whole session.
                                    log.warning("START_CAPTURE : CODE_ASTRO_OVEREXPOSURE_WARNING message receive (non-blocking, capture continues)")
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_DARK_TEMP_MISMATCH) or (ComResponse_message.code == protocol.CODE_ASTRO_DARK_NOT_FOUND):
                                    # User-requested (Sep 2026): treat this as non-blocking -
                                    # a dark-frame temperature mismatch affects noise-reduction
                                    # quality, not whether the capture itself can proceed.
                                    # Ignore and continue the session rather than aborting it.
                                    log.warning(f"START_CAPTURE : {getErrorCodeValueName(ComResponse_message.code)} message receive (non-blocking, capture continues)")
                                    # Protocol clarification (Sep 2026, user-confirmed): the REAL "session
                                    # started" confirmation is a SEPARATE notification
                                    # (CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING), not this direct command
                                    # response - this response is normally just used to set the flag below
                                    # and otherwise ignored, since that notification is what actually
                                    # unblocks the caller waiting on self.result_queue. This specific code can
                                    # still arrive LATER during an already-running session too (e.g. an
                                    # overexposure warning at dawn as ambient light increases) - only inject an
                                    # OK result here if takePhotoStarted is still False, i.e. this really is the
                                    # (blocking) response to the INITIAL start attempt with nothing else
                                    # coming to unblock it; if it is already True, the original wait was
                                    # already resolved by that earlier notification, and injecting a result
                                    # now would just be a stray, unconsumed queue entry.
                                    if not self.takePhotoStarted:
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success START_CAPTURE (dark temp mismatch ignored)", protocol.OK)
                                        self.needsContinueShooting = True
                                        self.needsContinueShootingPhoto = True
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_FUNCTION_BUSY):
                                    log.warning("START_CAPTURE : CODE_ASTRO_FUNCTION_BUSY message receive")
                                    if (self.takePhotoStarted):
                                        log.notice(f"CAPTURE IN PROGRESS Continue ...")
                                    else:
                                        log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                        await asyncio.sleep(1)
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_NEED_ADJUST_SHOOT_PARAM):
                                    log.warning("START_CAPTURE : CODE_ASTRO_NEED_ADJUST_SHOOT_PARAM message receive")
                                    if (self.takePhotoStarted):
                                        log.notice(f"CAPTURE IN PROGRESS Continue ...")
                                    else:
                                        log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                        await asyncio.sleep(1)
                                elif (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    self.takePhotoStarted = True
                            # CMD_ASTRO_START_TELE_MOSAIC = 11016; // Start Mosaic Capture
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_START_TELE_MOSAIC):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_START_TELE_MOSAIC")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code == protocol.CODE_ASTRO_NEED_GOTO):
                                    log.warning("START_CAPTURE : ASTRO_NEED_GOTO message receive")
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_OVEREXPOSURE_WARNING):
                                    # Same fix as the tele branch above - field-confirmed non-blocking.
                                    log.warning("START_CAPTURE : CODE_ASTRO_OVEREXPOSURE_WARNING message receive (non-blocking, capture continues)")
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_DARK_TEMP_MISMATCH) or (ComResponse_message.code == protocol.CODE_ASTRO_DARK_NOT_FOUND):
                                    # User-requested (Sep 2026): treat this as non-blocking -
                                    # a dark-frame temperature mismatch affects noise-reduction
                                    # quality, not whether the capture itself can proceed.
                                    # Ignore and continue the session rather than aborting it.
                                    log.warning(f"START_CAPTURE : {getErrorCodeValueName(ComResponse_message.code)} message receive (non-blocking, capture continues)")
                                    # Protocol clarification (Sep 2026, user-confirmed): the REAL "session
                                    # started" confirmation is a SEPARATE notification
                                    # (CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING), not this direct command
                                    # response - this response is normally just used to set the flag below
                                    # and otherwise ignored, since that notification is what actually
                                    # unblocks the caller waiting on self.result_queue. This specific code can
                                    # still arrive LATER during an already-running session too (e.g. an
                                    # overexposure warning at dawn as ambient light increases) - only inject an
                                    # OK result here if takePhotoStarted is still False, i.e. this really is the
                                    # (blocking) response to the INITIAL start attempt with nothing else
                                    # coming to unblock it; if it is already True, the original wait was
                                    # already resolved by that earlier notification, and injecting a result
                                    # now would just be a stray, unconsumed queue entry.
                                    if not self.takePhotoStarted:
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "Success START_CAPTURE (dark temp mismatch ignored)", protocol.OK)
                                        self.needsContinueShooting = True
                                        self.needsContinueShootingPhoto = True
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_FUNCTION_BUSY):
                                    log.warning("START_CAPTURE : CODE_ASTRO_FUNCTION_BUSY message receive")
                                    if (self.takePhotoStarted):
                                        log.notice(f"CAPTURE IN PROGRESS Continue ...")
                                    else:
                                        log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                        await asyncio.sleep(1)
                                elif (ComResponse_message.code == protocol.CODE_ASTRO_NEED_ADJUST_SHOOT_PARAM):
                                    log.warning("START_CAPTURE : CODE_ASTRO_NEED_ADJUST_SHOOT_PARAM message receive")
                                    if (self.takePhotoStarted):
                                        log.notice(f"CAPTURE IN PROGRESS Continue ...")
                                    else:
                                        log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                        await asyncio.sleep(1)
                                elif (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error START_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error START_CAPTURE", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    self.takePhotoStarted = True
                            # CMD_ASTRO_STOP_CAPTURE_RAW_LIVE_STACKING = 11006; // Stop Capture
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_STOP_CAPTURE_RAW_LIVE_STACKING):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_STOP_CAPTURE_RAW_LIVE_STACKING")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error STOP_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error STOP_CAPTURE", ComResponse_message.code)
                                    await asyncio.sleep(1)
                            # CMD_ASTRO_STOP_WIDE_CAPTURE_LIVE_STACKING = 11017; // Stop Capture ??
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_STOP_WIDE_CAPTURE_LIVE_STACKING):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_ASTRO_STOP_WIDE_CAPTURE_LIVE_STACKING")
                                log.debug(f"receive data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error STOP_CAPTURE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error STOP_CAPTURE", ComResponse_message.code)
                                    await asyncio.sleep(1)
                            # CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING = 15208 // Test Capture Ending
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING):
                                ResNotifyOperationState_message = notify.OperationStateNotify()
                                ResNotifyOperationState_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING")
                                log.debug(f"receive notification data >> {ResNotifyOperationState_message.state}")
                                log.debug(f">> {getOperationStateName(ResNotifyOperationState_message.state)}")

                                if ( self.command==protocol.CMD_ASTRO_GO_LIVE and ResNotifyOperationState_message.state == notify.OPERATION_STATE_IDLE):
                                    log.info("ASTRO CAPTURE IDLE >> EXIT")
                                    log.info("Success ASTRO GO LIVE ENDING")
                                    log.success("Success ASTRO GO LIVE ENDING")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO GO LIVE ENDING", 0)
                                    await asyncio.sleep(1)

                                if ( self.command==protocol.CMD_ASTRO_CONTINUE_SHOOTING and ResNotifyOperationState_message.state == notify.OPERATION_STATE_RUNNING):
                                    # we don't know last command yet!
                                    log.info("ASTRO CAPTURE RUNNING")
                                    log.success("ASTRO CAPTURE RUNNING")
                                    if self.needsContinueShootingPhoto:
                                        self.needsContinueShootingPhoto = False
                                        self.takePhotoStarted = True
                                    if self.needsContinueShootingWide:
                                        # BUG FIX (Sep 2026): was clearing a never-declared
                                        # self.needsContinueShootingWidePhoto instead of this
                                        # actual flag, so needsContinueShootingWide never reset
                                        # and could re-trigger takeWidePhotoStarted=True on a
                                        # later, unrelated CONTINUE_SHOOTING cycle.
                                        self.needsContinueShootingWide = False
                                        self.takeWidePhotoStarted = True
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO CAPTURE RUNNING", 0)
                                    await asyncio.sleep(1)

                                if ( self.command==protocol.CMD_ASTRO_START_CAPTURE_RAW_LIVE_STACKING and ResNotifyOperationState_message.state == notify.OPERATION_STATE_RUNNING):
                                    log.info("ASTRO CAPTURE RUNNING")
                                    log.success("ASTRO CAPTURE RUNNING")
                                    self.takePhotoStarted = True
                                    self.initialize_count()
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO CAPTURE RUNNING", 0)
                                    await asyncio.sleep(1)

                                if ( self.command==protocol.CMD_ASTRO_START_TELE_MOSAIC and ResNotifyOperationState_message.state == notify.OPERATION_STATE_RUNNING):
                                    log.info("ASTRO MOSAIC CAPTURE RUNNING")
                                    log.success("ASTRO MOSAIC CAPTURE RUNNING")
                                    self.takePhotoStarted = True
                                    self.initialize_count()
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO MOSAIC CAPTURE RUNNING", 0)
                                    await asyncio.sleep(1)

                                # Field-confirmed (Aug 2026): during a WIDE astro capture session,
                                # the firmware sends this TELE-named state notification instead of/
                                # alongside CMD_NOTIFY_STATE_WIDE_CAPTURE_RAW_LIVE_STACKING - same
                                # branches as that handler below, mirrored here so a wide session
                                # actually gets tracked (self.takeWidePhotoStarted/AstroWideCapture
                                # were never set otherwise, since the wide-named notification does
                                # not reliably fire).
                                if ( self.command==protocol.CMD_ASTRO_START_WIDE_CAPTURE_LIVE_STACKING and ResNotifyOperationState_message.state == notify.OPERATION_STATE_RUNNING):
                                    log.info("ASTRO WIDE CAPTURE RUNNING")
                                    log.success("ASTRO WIDE CAPTURE RUNNING")
                                    self.takeWidePhotoStarted = True
                                    self.initialize_count()
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO WIDE CAPTURE RUNNING", 0)
                                    await asyncio.sleep(1)

                                if ( ResNotifyOperationState_message.state == notify.OPERATION_STATE_RUNNING and self.RestartAstroCapture):
                                    self.AstroCapture = True

                                if ( ResNotifyOperationState_message.state == notify.OPERATION_STATE_RUNNING and self.RestartAstroWideCapture):
                                    self.AstroWideCapture = True

                                # OPERATION_STATE_STOPPED = 3; // Stopped
                                # Field-confirmed (Aug 2026): only one of tele/wide capture is
                                # ever genuinely active at a time, so self.takePhotoStarted and
                                # self.takeWidePhotoStarted are mutually exclusive - use them
                                # directly as the single source of truth for which session this
                                # STOPPED notification belongs to (self.command is NOT reliable
                                # here, since the firmware reuses this tele-named notification for
                                # wide sessions too - see comment above). A spurious/early STOPPED
                                # notification where neither flag is set yet (observed field case:
                                # right after CMD_ASTRO_START_WIDE_CAPTURE_LIVE_STACKING succeeds,
                                # before any RUNNING confirmation) is now explicitly ignored instead
                                # of being silently evaluated against every condition below.
                                if (ResNotifyOperationState_message.state == notify.OPERATION_STATE_STOPPED):
                                    if self.takeWidePhotoStarted:
                                        log.debug("ASTRO WIDE CAPTURE OK STOPPING >> EXIT")
                                        log.info("Success ASTRO WIDE CAPTURE ENDING")
                                        log.success("Success ASTRO WIDE CAPTURE ENDING")
                                        self.AstroWideCapture = False
                                        self.RestartAstroWideCapture = False
                                        self.takeWidePhotoStarted = False
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO WIDE CAPTURE ENDING", 0)
                                        await asyncio.sleep(1)
                                    elif self.takePhotoStarted:
                                        log.debug("ASTRO CAPTURE OK STOPPING >> EXIT")
                                        log.info("Success ASTRO CAPTURE ENDING")
                                        log.success("Success ASTRO CAPTURE ENDING")
                                        self.AstroCapture = False
                                        self.RestartAstroCapture = False
                                        self.takePhotoStarted = False
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO CAPTURE ENDING", 0)
                                        await asyncio.sleep(1)
                                    else:
                                        log.debug("STOPPED notification received but neither tele nor wide capture is currently marked as started - ignoring (likely stale/residual).")
                            # CMD_NOTIFY_STATE_CAPTURE_RAW_WIDE_LIVE_STACKING = 15236 // Test Capture Ending
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_STATE_WIDE_CAPTURE_RAW_LIVE_STACKING):
                                ResNotifyOperationState_message = notify.OperationStateNotify()
                                ResNotifyOperationState_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_STATE_CAPTURE_RAW_WIDE_LIVE_STACKING")
                                log.debug(f"receive notification data >> {ResNotifyOperationState_message.state}")
                                log.debug(f">> {getOperationStateName(ResNotifyOperationState_message.state)}")

                                if ( self.command==protocol.CMD_ASTRO_GO_LIVE and ResNotifyOperationState_message.state == notify.OPERATION_STATE_IDLE):
                                    log.info("ASTRO WIDE CAPTURE IDLE >> EXIT")
                                    log.info("Success ASTRO GO LIVE ENDING")
                                    log.success("Success ASTRO GO LIVE ENDING")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO GO LIVE ENDING", 0)
                                    await asyncio.sleep(1)

                                if ( self.command==protocol.CMD_ASTRO_START_WIDE_CAPTURE_LIVE_STACKING and ResNotifyOperationState_message.state == notify.OPERATION_STATE_RUNNING):
                                    log.info("ASTRO WIDE CAPTURE RUNNING")
                                    log.success("ASTRO WIDE CAPTURE RUNNING")
                                    self.takeWidePhotoStarted = True
                                    self.initialize_count()
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO WIDE CAPTURE RUNNING", 0)
                                    await asyncio.sleep(1)

                                if ( ResNotifyOperationState_message.state == notify.OPERATION_STATE_RUNNING and self.RestartAstroWideCapture):
                                    self.AstroWideCapture = True

                                # OPERATION_STATE_STOPPED = 3; // Stopped
                                # Same simplification as the tele-named handler above: use
                                # self.takeWidePhotoStarted as the authoritative signal, guard
                                # against a spurious/early STOPPED with an explicit else.
                                if (ResNotifyOperationState_message.state == notify.OPERATION_STATE_STOPPED):
                                    if self.takeWidePhotoStarted:
                                        log.debug("ASTRO WIDE CAPTURE OK STOPPING >> EXIT")
                                        log.info("Success ASTRO WIDE CAPTURE ENDING")
                                        log.success("Success ASTRO WIDE CAPTURE ENDING")
                                        self.AstroWideCapture = False
                                        self.RestartAstroWideCapture = False
                                        self.takeWidePhotoStarted = False
                                        await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO WIDE CAPTURE ENDING", 0)
                                        await asyncio.sleep(1)
                                    else:
                                        log.debug("STOPPED notification received but wide capture is not currently marked as started - ignoring (likely stale/residual).")
                            # CMD_NOTIFY_PROGRASS_CAPTURE_RAW_LIVE_STACKING = 15209 // Test Capture Ending
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_PROGRASS_CAPTURE_RAW_LIVE_STACKING):
                                ResNotifyProgressCaptureRawLiveStacking_message = notify.ProgressCaptureRawLiveStacking()
                                ResNotifyProgressCaptureRawLiveStacking_message.ParseFromString(WsPacket_message.data)
                                # Field-confirmed (Aug 2026): during a WIDE astro capture session,
                                # the firmware sends progress under this TELE-named notification
                                # instead of CMD_NOTIFY_PROGRASS_WIDE_CAPTURE_RAW_LIVE_STACKING
                                # (which never actually fires) - same pattern already fixed for
                                # simple photos (CMD_NOTIFY_PHOTO_STATE vs WIDE_FUNCTION_STATE).
                                # Without this check, wide session progress silently accumulated
                                # into the TELE counters (self.takePhotoCount/Stacked) while the
                                # WIDE ones (read by perform_read_astro_stacking_status_v3() via
                                # get_client_status()) stayed at 0 forever.
                                is_wide_session = (self.command == protocol.CMD_ASTRO_STOP_WIDE_CAPTURE_LIVE_STACKING or self.takeWidePhotoStarted)
                                if is_wide_session:
                                    self.takeWidePhotoStarted = True
                                    if self.RestartAstroWideCapture:
                                        self.AstroWideCapture = True
                                else:
                                    self.takePhotoStarted = True
                                    if self.RestartAstroCapture:
                                        self.AstroCapture = True
                                log.debug("Decoding CMD_NOTIFY_PROGRASS_CAPTURE_RAW_LIVE_STACKING")
                                log.debug(f"receive notification target_name >> {ResNotifyProgressCaptureRawLiveStacking_message.target_name}")
                                if ResNotifyProgressCaptureRawLiveStacking_message.target_name:
                                    self.currentTargetName = ResNotifyProgressCaptureRawLiveStacking_message.target_name
                                log.debug(f"receive notification total_count >> {ResNotifyProgressCaptureRawLiveStacking_message.total_count}")
                                update_count_type = ResNotifyProgressCaptureRawLiveStacking_message.update_type
                                if is_wide_session:
                                    if (update_count_type == 0 or update_count_type == 2):
                                       self.takeWidePhotoCount = ResNotifyProgressCaptureRawLiveStacking_message.current_count
                                    if (update_count_type == 1 or update_count_type == 2):
                                       self.takeWidePhotoStacked = ResNotifyProgressCaptureRawLiveStacking_message.stacked_count
                                    log.info(f"receive notification current_count >> {self.takeWidePhotoCount}")
                                    log.info(f"receive notification stacked_count >> {self.takeWidePhotoStacked}")
                                    message = f"current_count >> {self.takeWidePhotoCount} - stacked_count >> {self.takeWidePhotoStacked}"
                                else:
                                    if (update_count_type == 0 or update_count_type == 2):
                                       self.takePhotoCount = ResNotifyProgressCaptureRawLiveStacking_message.current_count
                                    if (update_count_type == 1 or update_count_type == 2):
                                       self.takePhotoStacked = ResNotifyProgressCaptureRawLiveStacking_message.stacked_count
                                    log.info(f"receive notification current_count >> {self.takePhotoCount}")
                                    log.info(f"receive notification stacked_count >> {self.takePhotoStacked}")
                                    message = f"current_count >> {self.takePhotoCount} - stacked_count >> {self.takePhotoStacked}"
                                # send a notification
                                await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)
                            # CMD_NOTIFY_PROGRASS_WIDE_CAPTURE_RAW_LIVE_STACKING = 15237 // Test Capture Ending
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_PROGRASS_WIDE_CAPTURE_RAW_LIVE_STACKING):
                                ResNotifyProgressCaptureRawLiveStacking_message = notify.ProgressCaptureRawLiveStacking()
                                ResNotifyProgressCaptureRawLiveStacking_message.ParseFromString(WsPacket_message.data)
                                self.takeWidePhotoStarted = True
                                if self.RestartAstroWideCapture:
                                    self.AstroWideCapture = True
                                log.debug("Decoding CMD_NOTIFY_PROGRASS_WIDE_CAPTURE_RAW_LIVE_STACKING")
                                log.debug(f"receive notification target_name >> {ResNotifyProgressCaptureRawLiveStacking_message.target_name}")
                                if ResNotifyProgressCaptureRawLiveStacking_message.target_name:
                                    self.currentTargetName = ResNotifyProgressCaptureRawLiveStacking_message.target_name
                                log.debug(f"receive notification total_count >> {ResNotifyProgressCaptureRawLiveStacking_message.total_count}")
                                update_count_type = ResNotifyProgressCaptureRawLiveStacking_message.update_type
                                if (update_count_type == 0 or update_count_type == 2):
                                   self.takeWidePhotoCount = ResNotifyProgressCaptureRawLiveStacking_message.current_count
                                if (update_count_type == 1 or update_count_type == 2):
                                   self.takeWidePhotoStacked = ResNotifyProgressCaptureRawLiveStacking_message.stacked_count
                                log.info(f"receive notification current_count >> {self.takeWidePhotoCount}")
                                log.info(f"receive notification stacked_count >> {self.takeWidePhotoStacked}")
                                message = f"current_count >> {self.takeWidePhotoCount} - stacked_count >> {self.takeWidePhotoStacked}"
                                # send a notification
                                await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_PROGRESS_CAPTURE_MOSAIC):
                                ResNotifyProgressCaptureMosaic_message = notify.ProgressCaptureMosaic()
                                ResNotifyProgressCaptureMosaic_message.ParseFromString(WsPacket_message.data)
                                self.takePhotoStarted = True
                                if self.RestartAstroCapture:
                                    self.AstroCapture = True
                                log.debug("Decoding CMD_NOTIFY_PROGRESS_CAPTURE_MOSAIC")
                                log.debug(f"receive notification target_name >> {ResNotifyProgressCaptureMosaic_message.target_name}")
                                if ResNotifyProgressCaptureMosaic_message.target_name:
                                    self.currentTargetName = ResNotifyProgressCaptureMosaic_message.target_name
                                log.debug(f"receive notification total_count >> {ResNotifyProgressCaptureMosaic_message.total_count}")
                                update_count_type = ResNotifyProgressCaptureMosaic_message.update_type
                                if (update_count_type == 0 or update_count_type == 2):
                                   self.takeMosaicCount = ResNotifyProgressCaptureMosaic_message.current_count
                                if (update_count_type == 1 or update_count_type == 2):
                                   self.takeMosaicStacked = ResNotifyProgressCaptureMosaic_message.stacked_count
                                log.info(f"receive notification current_count >> {self.takeMosaicCount}")
                                log.info(f"receive notification stacked_count >> {self.takeMosaicStacked}")
                                message = f"current_count >> {self.takeMosaicCount} - stacked_count >> {self.takeMosaicStacked}"
                                # send a notification
                                await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)
                            # CMD_CAMERA_TELE_SET_ALL_PARAMS
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_SET_ALL_PARAMS):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_SET_ALL_PARAMS")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA SET ALL PARAMS {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA SET ALL PARAMS", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    # Signal the ping and receive functions to stop
                                    log.info("Success CAMERA SET ALL PARAM OK >> EXIT")
                                    log.success("Success CAMERA SET ALL PARAM")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET ALL PARAMS", ComResponse_message.code)
                                    await asyncio.sleep(1)
                            # CMD_CAMERA_TELE_GET_ALL_PARAMS
                            elif (self.command == protocol.CMD_CAMERA_TELE_GET_ALL_PARAMS and WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_ALL_PARAMS):
                                common_param_instance = base__pb2.CommonParam()
                                # Populate fields of common_param_instance
                                ResGetAllParams_message = camera.ResGetAllParams()
                                # Add common_param_instance to the repeated field all_params
                                ResGetAllParams_message.all_params.append(common_param_instance)

                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_ALL_PARAMS")
                                log.debug(f"receive request response data >> {ResGetAllParams_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ResGetAllParams_message.code)}")
                                if (ResGetAllParams_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET ALL_PARAMS {getErrorCodeValueName(ResGetAllParams_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET ALL PARAMS", ResGetAllParams_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    # Signal the ping and receive functions to stop
                                    log.info("Success CAMERA GET ALL_PARAMS OK >> EXIT")
                                    log.success("Success CAMERA GET ALL_PARAMS")
                                    # Create a dictionary to store the content
                                    res_get_all_params_data = {
                                        "all_params": [],
                                        "code": ResGetAllParams_message.code
                                    }
                                    for common_param_instance in ResGetAllParams_message.all_params:
                                        common_param_data = {
                                            "hasAuto": common_param_instance.hasAuto,
                                            "auto_mode": common_param_instance.auto_mode,
                                            "id": common_param_instance.id,
                                            "mode_index": common_param_instance.mode_index,
                                            "index": common_param_instance.index,
                                            "continue_value": common_param_instance.continue_value
                                        }
                                        res_get_all_params_data["all_params"].append(common_param_data)
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET ALL_PARAMS", res_get_all_params_data)
                                    await asyncio.sleep(1)
                            # CMD_CAMERA_WIDE_SET_ALL_PARAMS
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_SET_ALL_PARAMS):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_WIDE_SET_ALL_PARAMS")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA WIDE SET ALL PARAMS {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA WIDE SET ALL PARAMS", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    # Signal the ping and receive functions to stop
                                    log.info("Success CAMERA WIDE SET ALL PARAM OK >> EXIT")
                                    log.success("Success CAMERA WIDE SET ALL PARAM")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA WIDE SET ALL PARAMS", ComResponse_message.code)
                                    await asyncio.sleep(1)
                            # CMD_CAMERA_WIDE_GET_ALL_PARAMS
                            elif (self.command == protocol.CMD_CAMERA_WIDE_GET_ALL_PARAMS and WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_GET_ALL_PARAMS):
                                common_param_instance = base__pb2.CommonParam()
                                # Populate fields of common_param_instance
                                ResGetAllParams_message = camera.ResGetAllParams()
                                # Add common_param_instance to the repeated field all_params
                                ResGetAllParams_message.all_params.append(common_param_instance)

                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_WIDE_GET_ALL_PARAMS")
                                log.debug(f"receive request response data >> {ResGetAllParams_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ResGetAllParams_message.code)}")
                                if (ResGetAllParams_message.code != protocol.OK):
                                    log.error(f"Error CAMERA _WIDE_GET ALL_PARAMS {getErrorCodeValueName(ResGetAllParams_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA_WIDE_GET ALL PARAMS", ResGetAllParams_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    # Signal the ping and receive functions to stop
                                    log.info("Success CAMERA_WIDE_GET ALL_PARAMS OK >> EXIT")
                                    log.success("Success CAMERA_WIDE_GET ALL_PARAMS")
                                    # Create a dictionary to store the content
                                    res_get_all_params_data = {
                                        "all_params": [],
                                        "code": ResGetAllParams_message.code
                                    }
                                    for common_param_instance in ResGetAllParams_message.all_params:
                                        common_param_data = {
                                            "hasAuto": common_param_instance.hasAuto,
                                            "auto_mode": common_param_instance.auto_mode,
                                            "id": common_param_instance.id,
                                            "mode_index": common_param_instance.mode_index,
                                            "index": common_param_instance.index,
                                            "continue_value": common_param_instance.continue_value
                                        }
                                        res_get_all_params_data["all_params"].append(common_param_data)
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA _WIDE_GET ALL_PARAMS", res_get_all_params_data)
                                    await asyncio.sleep(1)
                            # CMD_CAMERA_TELE_SET_FEATURE_PARAM
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_SET_FEATURE_PARAM):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_SET_FEATURE_PARAM")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA FEATURE PARAM {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA SET FEATURE PARAM", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    # Signal the ping and receive functions to stop
                                    log.info("Success CAMERA SET FEATURE PARAM OK >> EXIT")
                                    log.success("Success CAMERA SET FEATURE PARAM")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET FEATURE PARAM", ComResponse_message.code)
                            # CMD_CAMERA_TELE_GET_ALL_FEATURE_PARAMS
                            elif (self.command == protocol.CMD_CAMERA_TELE_GET_ALL_FEATURE_PARAMS and WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_ALL_FEATURE_PARAMS):
                                common_param_instance = base__pb2.CommonParam()
                                # Populate fields of common_param_instance
                                ResGetAllFeatureParams_message = camera.ResGetAllFeatureParams()
                                # Add common_param_instance to the repeated field all_feature_params
                                ResGetAllFeatureParams_message.all_feature_params.append(common_param_instance)

                                ResGetAllFeatureParams_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_ALL_FEATURE_PARAMS")
                                log.debug(f"receive request response data >> {ResGetAllFeatureParams_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ResGetAllFeatureParams_message.code)}")
                                if (ResGetAllFeatureParams_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET ALL FEATURE PARAMS {getErrorCodeValueName(ResGetAllFeatureParams_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET ALL FEATURE PARAMS", ResGetAllFeatureParams_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    # Create a dictionary to store the content
                                    res_get_all_params_data = {
                                        "all_feature_params": [],
                                        "code": ResGetAllFeatureParams_message.code
                                    }
                                    for common_param_instance in ResGetAllFeatureParams_message.all_feature_params:
                                        common_param_data = {
                                            "hasAuto": common_param_instance.hasAuto,
                                            "auto_mode": common_param_instance.auto_mode,
                                            "id": common_param_instance.id,
                                            "mode_index": common_param_instance.mode_index,
                                            "index": common_param_instance.index,
                                            "continue_value": common_param_instance.continue_value
                                        }
                                        res_get_all_params_data["all_feature_params"].append(common_param_data)
                                    log.info(f"Success CAMERA GET ALL FEATURE PARAMS")
                                    log.success(f"Success CAMERA GET ALL FEATURE PARAMS")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET ALL FEATURE PARAMS", res_get_all_params_data)
                            # CMD_CAMERA_TELE_SET_EXP_MODE
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_SET_EXP_MODE and self.toDoSetExpMode == True):
                                self.toDoSetExpMode = False
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_SET_EXP_MODE")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA SET EXP MODE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA SET EXP MODE", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA SET EXP MODE OK >> EXIT")
                                    log.success(f"Success CAMERA SET EXP MODE:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET EXP MODE", ComResponse_message.code)
                            elif (self.command == protocol.CMD_CAMERA_TELE_SET_EXP_MODE and WsPacket_message.cmd==protocol.CMD_NOTIFY_TELE_SET_PARAM and self.toDoSetExpMode == True):
                                ResGetAllParams_message = camera.ResGetAllParams()
                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)

                                # Access the first common_param_instance directly
                                common_param_instance = ResGetAllParams_message.all_params[0]
                                log.debug("Decoding EXP_MODE CMD_NOTIFY_TELE_SET_PARAM")
                                log.debug(f"receive request response data >> {common_param_instance}")
                                log.debug(f">> {getErrorCodeValueName(ResGetAllParams_message.code)}")

                                # Check the specific condition and take actions accordingly
                                if (common_param_instance.id == 0):
                                    self.toDoSetWideExpMode = False
                                    log.info("CAMERA SET TELE EXP MODE OK >> EXIT")
                                    log.success(f"Success CAMERA SET TELE EXP MODE:  {common_param_instance.auto_mode}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET TELE EXP MODE", protocol.OK)
                            # CMD_CAMERA_TELE_SET_EXP
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_SET_EXP and self.toDoSetExp == True):
                                self.toDoSetExp == False
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_SET_EXP")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA SET EXP {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA SET EXP", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA SET EXP OK >> EXIT")
                                    log.success(f"Success CAMERA SET EXP:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET EXP", ComResponse_message.code)
                            elif (self.command == protocol.CMD_CAMERA_TELE_SET_EXP and WsPacket_message.cmd==protocol.CMD_NOTIFY_TELE_SET_PARAM and self.toDoSetExp == True):
                                ResGetAllParams_message = camera.ResGetAllParams()
                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)

                                # Access the first common_param_instance directly
                                common_param_instance = ResGetAllParams_message.all_params[0]
                                log.debug("Decoding EXP CMD_NOTIFY_TELE_SET_PARAM")
                                log.debug(f"receive request response data >> {common_param_instance}")
                                log.debug(f">> {getErrorCodeValueName(ResGetAllParams_message.code)}")

                                # Check the specific condition and take actions accordingly
                                if (common_param_instance.id == 0):
                                    self.toDoSetExp = False
                                    log.info("CAMERA SET TELE EXP OK >> EXIT")
                                    log.success(f"Success CAMERA SET TELE EXP:  {common_param_instance.index}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET TELE EXP", protocol.OK)
                            # CMD_CAMERA_TELE_GET_EXP
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_EXP and WsPacket_message.type == 3):
                                ComResponseWithDouble_message = base__pb2.ComResWithDouble()
                                ComResponseWithDouble_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_EXP")
                                log.debug(f"receive request response data >> {ComResponseWithDouble_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponseWithDouble_message.code)}")
                                if (ComResponseWithDouble_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET EXP {getErrorCodeValueName(ComResponseWithDouble_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET EXP", ComResponseWithDouble_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET EXP OK >> EXIT")
                                    log.success(f"Success CAMERA GET EXP:  {ComResponseWithDouble_message.value}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET EXP", ComResponseWithDouble_message)
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_EXP):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_EXP")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET EXP {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET EXP", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET EXP OK >> EXIT")
                                    log.success(f"Success CAMERA GET EXP:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET EXP", ComResponse_message.code)
                            # CMD_CAMERA_TELE_SET_GAIN
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_SET_GAIN and WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_SET_GAIN and self.toDoSetGain == True):
                                self.toDoSetGain == False
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_SET_GAIN")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA SET GAIN {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA SET GAIN", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA SET GAIN OK >> EXIT")
                                    log.success(f"Success CAMERA SET GAIN:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET GAIN", ComResponse_message.code)
                            elif (self.command == protocol.CMD_CAMERA_TELE_SET_GAIN and WsPacket_message.cmd==protocol.CMD_NOTIFY_TELE_SET_PARAM and self.toDoSetGain == True):
                                ResGetAllParams_message = camera.ResGetAllParams()
                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)

                                # Access the first common_param_instance directly
                                common_param_instance = ResGetAllParams_message.all_params[0]
                                log.debug("Decoding GAIN CMD_NOTIFY_TELE_SET_PARAM")
                                log.debug(f"receive request response data >> {common_param_instance}")
                                log.debug(f">> {getErrorCodeValueName(ResGetAllParams_message.code)}")

                                # Check the specific condition and take actions accordingly
                                if common_param_instance.id == 1:
                                    self.toDoSetGain = False
                                    log.info("CAMERA SET TELE GAIN >> EXIT")
                                    log.success(f"Success CAMERA SET TELE GAIN: index {common_param_instance.index}")
                                    await self.result_receive_messages(
                                        self.command,
                                        WsPacket_message.cmd,
                                        Dwarf_Result.OK,
                                        "OK CAMERA SET TELE GAIN",
                                        protocol.OK
                                    )
                            # CMD_CAMERA_TELE_GET_GAIN
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_GAIN and WsPacket_message.type == 3):
                                ComResWithInt_message = base__pb2.ComResWithInt()
                                ComResWithInt_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_GAIN")
                                log.debug(f"receive request response data >> {ComResWithInt_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResWithInt_message.code)}")
                                if (ComResWithInt_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET GAIN {getErrorCodeValueName(ComResWithInt_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET GAIN", ComResWithInt_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET GAIN OK >> EXIT")
                                    log.success(f"Success CAMERA GET GAIN:  {ComResWithInt_message.value}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET GAIN", ComResWithInt_message)
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_GAIN):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_GAIN")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET GAIN {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET GAIN", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET GAIN OK >> CONTINUE TO GET VALUE")
                                    #log.success(f"Success CAMERA GET GAIN:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    #await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET GAIN", ComResponse_message.code)
                            # CMD_CAMERA_TELE_GET_GAIN MODE
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_GAIN_MODE and WsPacket_message.type == 3):
                                ComResWithInt_message = base__pb2.ComResWithInt()
                                ComResWithInt_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_GAIN_MODE")
                                log.debug(f"receive request response data >> {ComResWithInt_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResWithInt_message.code)}")
                                if (ComResWithInt_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET GAIN MODE {getErrorCodeValueName(ComResWithInt_message.code)} >> EXIT")
                                    # Signal the ping and receive functions to stop
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET GAIN MODE", ComResWithInt_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    # Signal the ping and receive functions to stop
                                    log.info("CAMERA GET GAIN MODE OK >> EXIT")
                                    log.success(f"Success CAMERA GET GAIN MODE:  {ComResWithInt_message.value}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET GAIN", ComResWithInt_message)
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_GAIN_MODE):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_GAIN_MODE")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET GAIN MODE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET GAIN MODE", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET GAIN MODE OK >> EXIT")
                                    log.success(f"Success CAMERA GET GAIN MODE:  {ComResWithInt_message.value}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET GAIN", ComResWithInt_message.code)
                            # CMD_CAMERA_TELE_GET_BRIGHTNESS
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_BRIGHTNESS and WsPacket_message.type == 3):
                                ComResWithInt_message = base__pb2.ComResWithInt()
                                ComResWithInt_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_BRIGHTNESS")
                                log.debug(f"receive request response data >> {ComResWithInt_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResWithInt_message.code)}")
                                if (ComResWithInt_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET BRIGHTNESS {getErrorCodeValueName(ComResWithInt_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET BRIGHTNESS", ComResWithInt_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET BRIGHTNESS MODE OK >> EXIT")
                                    log.success(f"Success CAMERA GET BRIGHTNESS:  {ComResWithInt_message.value}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET BRIGHTNESS", ComResWithInt_message)
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_SET_IRCUT):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_SET_IRCUT")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA SET IRCUT {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA SET IRCUT", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA SET IRCUT OK >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET IRCUT", ComResponse_message.code)
                                    log.success(f"Success CAMERA SET IRCUT:  {getErrorCodeValueName(ComResponse_message.code)}")
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_IRCUT and WsPacket_message.type == 3):
                                ComResWithInt_message = base__pb2.ComResWithInt()
                                ComResWithInt_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_IRCUT")
                                log.debug(f"receive request response data >> {ComResWithInt_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResWithInt_message.code)}")
                                if (ComResWithInt_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET IRCUT {getErrorCodeValueName(ComResWithInt_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET IRCUT", ComResWithInt_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET IRCUT OK >> EXIT")
                                    log.success(f"Success CAMERA GET IRCUT:  {ComResWithInt_message.value}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET IRCUT", ComResWithInt_message.code)
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_TELE_GET_IRCUT):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_TELE_GET_IRCUT")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET IRCUT {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET IRCUT", ComResponse_message)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA SET GRCUT OK >> EXIT")
                                    log.success(f"Success CAMERA GET IRCUT:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET IRCUT", ComResponse_message.code)
                            # CMD_CAMERA_WIDE_SET_EXP_MODE
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_SET_EXP_MODE and self.toDoSetWideExpMode == True):
                                self.toDoSetWideExpMode = False
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_WIDE_SET_EXP_MODE")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA SET WIDE EXP MODE {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA SET WIDE EXP MODE", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA SET WIDE EXP MODE OK >> EXIT")
                                    log.success(f"Success CAMERA SET WIDE EXP MODE:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET WIDE EXP MODE", ComResponse_message.code)
                            elif (self.command == protocol.CMD_CAMERA_WIDE_SET_EXP_MODE and WsPacket_message.cmd==protocol.CMD_NOTIFY_WIDE_SET_PARAM and self.toDoSetWideExpMode == True):
                                ResGetAllParams_message = camera.ResGetAllParams()
                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)

                                # Access the first common_param_instance directly
                                common_param_instance = ResGetAllParams_message.all_params[0]
                                log.debug("Decoding EXP_MODE CMD_NOTIFY_WIDE_SET_PARAM")
                                log.debug(f"receive request response data >> {common_param_instance}")
                                log.debug(f">> {getErrorCodeValueName(ResGetAllParams_message.code)}")

                                # Check the specific condition and take actions accordingly
                                if (common_param_instance.id == 0):
                                    self.toDoSetWideExpMode = False
                                    log.info("CAMERA SET WIDE EXP MODE OK >> EXIT")
                                    log.success(f"Success CAMERA SET WIDE EXP MODE:  {common_param_instance.auto_mode}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET WIDE EXP MODE", protocol.OK)
                            # CMD_CAMERA_WIDE_SET_EXP
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_SET_EXP and self.toDoSetWideExp == True):
                                self.toDoSetWideExp == False
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_WIDE_SET_EXP")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA SET WIDE EXP {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA SET WIDE EXP", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA SET WIDE EXP OK >> EXIT")
                                    log.success(f"Success CAMERA SET WIDE EXP:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET WIDE EXP", ComResponse_message.code)
                            elif (self.command == protocol.CMD_CAMERA_WIDE_SET_EXP and WsPacket_message.cmd==protocol.CMD_NOTIFY_WIDE_SET_PARAM and self.toDoSetWideExp == True):
                                ResGetAllParams_message = camera.ResGetAllParams()
                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)

                                # Access the first common_param_instance directly
                                common_param_instance = ResGetAllParams_message.all_params[0]
                                log.debug("Decoding EXP CMD_NOTIFY_WIDE_SET_PARAM")
                                log.debug(f"receive request response data >> {common_param_instance}")
                                log.debug(f">> {getErrorCodeValueName(ResGetAllParams_message.code)}")

                                # Check the specific condition and take actions accordingly
                                if (common_param_instance.id == 0):
                                    self.toDoSetWideExp = False
                                    log.info("CAMERA SET WIDE EXP OK >> EXIT")
                                    log.success(f"Success CAMERA SET WIDE EXP:  {common_param_instance.index}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET WIDE EXP", protocol.OK)
                            # CMD_CAMERA_WIDE_GET_EXP
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_GET_EXP and WsPacket_message.type == 3):
                                ComResponseWithDouble_message = base__pb2.ComResWithDouble()
                                ComResponseWithDouble_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_WIDE_GET_EXP")
                                log.debug(f"receive request response data >> {ComResponseWithDouble_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponseWithDouble_message.code)}")
                                if (ComResponseWithDouble_message.code != protocol.OK):
                                    log.error(f"Error CAMERA WIDE GET EXP {getErrorCodeValueName(ComResponseWithDouble_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA WIDE GET EXP", ComResponseWithDouble_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET WIDE EXP OK >> EXIT")
                                    log.success(f"Success CAMERA WIDE GET EXP:  {ComResponseWithDouble_message.value}")
                                    data = { "code" : ComResponseWithDouble_message.code , "value" : ComResponseWithDouble_message.value}
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA WIDE GET EXP", data)
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_GET_EXP):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_WIDE_GET_EXP")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA WIDE GET EXP {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET EXP", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET EXP OK >> CONTINUE TO GET VALUE")
                                    #log.success(f"Success CAMERA WIDE GET EXP:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    #await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET EXP", ComResponse_message.code)
                            # CMD_CAMERA_WIDE_SET_GAIN
                            elif (self.command == protocol.CMD_CAMERA_WIDE_SET_GAIN and WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_SET_GAIN and self.toDoSetWideGain == True):
                                self.toDoSetWideGain == False

                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_WIDE_SET_GAIN")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA SET WIDE  GAIN {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA SET WIDE  GAIN", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA SET WIDE GAIN OK >> EXIT")
                                    log.success(f"Success CAMERA SET WIDE  GAIN:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA SET WIDE  GAIN", ComResponse_message.code)
                            elif (self.command == protocol.CMD_CAMERA_WIDE_SET_GAIN and WsPacket_message.cmd==protocol.CMD_NOTIFY_WIDE_SET_PARAM and self.toDoSetWideGain == True):
                                ResGetAllParams_message = camera.ResGetAllParams()
                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)

                                # Access the first common_param_instance directly
                                common_param_instance = ResGetAllParams_message.all_params[0]
                                log.debug("Decoding GAIN CMD_NOTIFY_WIDE_SET_PARAM")
                                log.debug(f"receive request response data >> {common_param_instance}")
                                log.debug(f">> {getErrorCodeValueName(ResGetAllParams_message.code)}")

                                # Check the specific condition and take actions accordingly
                                if common_param_instance.id == 1:
                                    self.toDoSetWideGain = False
                                    log.info("CAMERA SET WIDE GAIN >> EXIT")
                                    log.success(f"Success CAMERA SET WIDE GAIN: index {common_param_instance.index}")
                                    await self.result_receive_messages(
                                        self.command,
                                        WsPacket_message.cmd,
                                        Dwarf_Result.OK,
                                        "OK CAMERA SET WIDE GAIN",
                                        protocol.OK
                                    )
                            # CMD_CAMERA_WIDE_GET_GAIN
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_GET_GAIN and WsPacket_message.type == 3):
                                ComResWithInt_message = base__pb2.ComResWithInt()
                                ComResWithInt_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_WIDE_GET_GAIN")
                                log.debug(f"receive request response data >> {ComResWithInt_message}")
                                log.debug(f">> {getErrorCodeValueName(ComResWithInt_message.code)}")
                                if (ComResWithInt_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET WIDE GAIN {getErrorCodeValueName(ComResWithInt_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET WIDE GAIN", ComResWithInt_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET WIDE GAIN OK >> EXIT ")
                                    log.success(f"Success CAMERA GET WIDE GAIN:  {ComResWithInt_message.value}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET WIDE GAIN", ComResWithInt_message.value)
                            elif (WsPacket_message.cmd==protocol.CMD_CAMERA_WIDE_GET_GAIN):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_CAMERA_WIDE_GET_GAIN")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error CAMERA GET WIDE GAIN {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR CAMERA GET WIDE GAIN", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CAMERA GET WIDE GAIN OK >> CONTINUE TO GET VALUE")
                                    #log.success(f"Success CAMERA GET WIDE GAIN:  {getErrorCodeValueName(ComResponse_message.code)}")
                                    #await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CAMERA GET WIDE GAIN", ComResponse_message.code)
                            # CMD_NOTIFY_TELE_SET_PARAM ignore multiple message
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_TELE_SET_PARAM):
                                # send a notification
                                common_param_instance = base__pb2.CommonParam()
                                ResGetAllParams_message = camera.ResGetAllParams()
                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)
                                res_get_all_params_data = {
                                    "all_params": [],
                                    "code": ResGetAllParams_message.code
                                }
                                for common_param_instance in ResGetAllParams_message.all_params:
                                    common_param_data = {
                                        "hasAuto": common_param_instance.hasAuto,
                                        "auto_mode": common_param_instance.auto_mode,
                                        "id": common_param_instance.id,
                                        "mode_index": common_param_instance.mode_index,
                                        "index": common_param_instance.index,
                                        "continue_value": common_param_instance.continue_value
                                    }
                                    res_get_all_params_data["all_params"].append(common_param_data)
                                log.debug(f"received CMD_NOTIFY_TELE_SET_PARAM : {res_get_all_params_data}")
                                # Log the data received
                                all_params = res_get_all_params_data.get("all_params", [])
                                if len(all_params) > 0:                            
                                    fct_log_detail_tele_param(param = all_params[0])
                                else:
                                    log.info(f"Logging TELE Param: No DATA!")
                                # send a notification
                                message = f"CMD_NOTIFY_TELE_SET_PARAM received (notify)"
                                await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)
                            # CMD_NOTIFY_WIDE_SET_PARAM ignore multiple message
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_WIDE_SET_PARAM):
                                # send a notification
                                common_param_instance = base__pb2.CommonParam()
                                ResGetAllParams_message = camera.ResGetAllParams()
                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)
                                res_get_all_params_data = {
                                    "all_params": [],
                                    "code": ResGetAllParams_message.code
                                }
                                for common_param_instance in ResGetAllParams_message.all_params:
                                    common_param_data = {
                                        "hasAuto": common_param_instance.hasAuto,
                                        "auto_mode": common_param_instance.auto_mode,
                                        "id": common_param_instance.id,
                                        "mode_index": common_param_instance.mode_index,
                                        "index": common_param_instance.index,
                                        "continue_value": common_param_instance.continue_value
                                    }
                                    res_get_all_params_data["all_params"].append(common_param_data)
                                log.debug(f"received CMD_NOTIFY_WIDE_SET_PARAM : {res_get_all_params_data}")
                                # Log the data received
                                all_params = res_get_all_params_data.get("all_params", [])
                                if len(all_params) > 0:                            
                                    fct_log_detail_wide_param(param = all_params[0])
                                else:
                                    log.info(f"Logging WIDE Param: No DATA!")
                                # send a notification
                                message = f"CMD_NOTIFY_WIDE_SET_PARAM received (notify)"
                                await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)
                            # CMD_NOTIFY_SET_FEATURE_PARAM ignore multiple message
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_SET_FEATURE_PARAM):
                                # send a notification
                                common_param_instance = base__pb2.CommonParam()
                                ResGetAllParams_message = camera.ResGetAllParams()
                                ResGetAllParams_message.ParseFromString(WsPacket_message.data)
                                res_get_all_params_data = {
                                    "all_params": [],
                                    "code": ResGetAllParams_message.code
                                }
                                for common_param_instance in ResGetAllParams_message.all_params:
                                    common_param_data = {
                                        "hasAuto": common_param_instance.hasAuto,
                                        "auto_mode": common_param_instance.auto_mode,
                                        "id": common_param_instance.id,
                                        "mode_index": common_param_instance.mode_index,
                                        "index": common_param_instance.index,
                                        "continue_value": common_param_instance.continue_value
                                    }
                                    res_get_all_params_data["all_params"].append(common_param_data)
                                log.debug(f"received CMD_NOTIFY_SET_FEATURE_PARAM : {res_get_all_params_data}")
                                # Log the data received
                                all_params = res_get_all_params_data.get("all_params", [])
                                if len(all_params) > 0:                            
                                    fct_log_feature_param(param = all_params[0])
                                else:
                                    log.info(f"Logging Features Param: No DATA!")
                                # send a notification
                                message = f"CMD_NOTIFY_SET_FEATURE_PARAM received (notify)"
                                await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)
                            # CMD_ASTRO_START_EQ_SOLVING
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_START_EQ_SOLVING):
                                ResStartEqSolving_message = astro.ResStartEqSolving()
                                ResStartEqSolving_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_ASTRO_START_EQ_SOLVING")
                                log.debug(f"receive request response data >> {ResStartEqSolving_message}")
                                log.debug(f" ASTRO START EQ SOLVING azi_err:  {ResStartEqSolving_message.azi_err}")
                                log.debug(f" ASTRO START EQ SOLVING alt_err:  {ResStartEqSolving_message.alt_err}")
                                log.debug(f">> {getErrorCodeValueName(ResStartEqSolving_message.code)}")
                                # Cached regardless of success/error (user-
                                # requested Sep 2026: UI feedback without
                                # reading logs) - even a failed attempt's
                                # azi_err/alt_err are useful diagnostic
                                # info showing how far off alignment was
                                # at the point of failure.
                                self.eqAziErr = ResStartEqSolving_message.azi_err
                                self.eqAltErr = ResStartEqSolving_message.alt_err
                                if (ResStartEqSolving_message.code != protocol.OK):
                                    log.error(f"Error ASTRO START EQ SOLVING {getErrorCodeValueName(ResStartEqSolving_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR ASTRO START EQ SOLVING", ResStartEqSolving_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CMD_ASTRO_START_EQ_SOLVING >> EXIT ")
                                    log.success(f"Success ASTRO START EQ SOLVING azi_err:  {ResStartEqSolving_message.azi_err}")
                                    log.success(f"Success ASTRO START EQ SOLVING alt_err:  {ResStartEqSolving_message.alt_err}")
                                    await self.result_receive_messages(
                                        self.command, WsPacket_message.cmd, Dwarf_Result.OK,
                                        "OK CAMERA ASTRO START EQ SOLVING", ResStartEqSolving_message.code,
                                        azi_err=ResStartEqSolving_message.azi_err,
                                        alt_err=ResStartEqSolving_message.alt_err,
                                    )
                            # CMD_ASTRO_STOP_EQ_SOLVING
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_STOP_EQ_SOLVING and WsPacket_message.type == 3):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_ASTRO_STOP_EQ_SOLVING")
                                log.debug(f"receive request response data >> {ComResponse_message}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if (ComResponse_message.code != protocol.OK):
                                    log.error(f"Error ASTRO STOP EQ SOLVING {getErrorCodeValueName(ComResponse_message.code)} >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "ERROR ASTRO STOP EQ SOLVING", ComResponse_message.code)
                                    await asyncio.sleep(1)
                                else:
                                    log.info("CMD_ASTRO_STOP_EQ_SOLVING STOPPING >> EXIT ")
                                    log.success(f"Success ASTRO STOP EQ SOLVING:  {ComResponse_message.code}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK ASTRO STOP EQ SOLVING ", ComResponse_message.code)
                            # CMD_NOTIFY_EQ_SOLVING_STATE = 15239; //EQ check status
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_EQ_SOLVING_STATE):
                                ResNotifyEqSolvingState_message = notify.EqSolvingState()
                                ResNotifyEqSolvingState_message.ParseFromString(WsPacket_message.data)

                                log.debug("Decoding CMD_NOTIFY_EQ_SOLVING_STATE")
                                # V3 : le message EqSolvingState n'a plus de champ 'step' ni
                                # d'enum imbrique 'Action' (presents dans l'ancien
                                # ResNotifyEqSolvingState) - seul 'state' subsiste.
                                log.debug(f"receive notification state >> {ResNotifyEqSolvingState_message.state}")
                                log.debug(f">> {getAstroStateName(ResNotifyEqSolvingState_message.state)}")

                                if (self.startEQSolving == False):
                                    self.startEQSolving = True
                                    log.info("Starting EQ SOLVING")
                                    message = f"EQ SOLVING: Starting.."
                                    await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)

                                log.info("Continue Decoding CMD_ASTRO_START_EQ_SOLVING")
                                message = f"EQ SOLVING: State:{getAstroStateName(ResNotifyEqSolvingState_message.state)}"
                                await self.result_notification_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, message, 0)

                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_POWER_OFF):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_NOTIFY_POWER_OFF")
                                log.debug(f"receive request response data >> {ComResponse_message.code}")
                                log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")
                                log.success("CMD_NOTIFY_POWER_OFF received >> EXIT")
                                self.PowerOffNotified = True
                                await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "POWER OFF", protocol.OK)
                                # disconnect  
                                await asyncio.sleep(1)
                                await self.disconnect()
                            # notify Battery level
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_ELE):
                                ComResWithInt_message_message = base__pb2.ComResWithInt()
                                ComResWithInt_message_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_NOTIFY_ELE")
                                log.debug(f"receive request response value >> {ComResWithInt_message_message.value}")
                                log.debug(f">> {getErrorCodeValueName(ComResWithInt_message_message.code)}")
                                value = ComResWithInt_message_message.value
                                # Kept when it moved by 10 points or more,
                                # or when the shown one is 15 minutes old
                                # (user-reported Dec 2026): while a program
                                # runs, the periodic GET_DEVICE_STATE_INFO
                                # health check is not sent, so this
                                # notification (every 64 s) is the only
                                # source of the battery %, and with the 10
                                # points filter alone the display stayed
                                # frozen for the whole session (69% shown,
                                # 64% real).
                                previous = self.BatteryLevelDwarf
                                now = time.monotonic()
                                stale = (getattr(self, "_battery_set_at", None) is None
                                         or now - self._battery_set_at >= BATTERY_REFRESH_S)
                                if (previous is None or abs(previous - value) >= 10 or ((value == 100) and abs(previous - value) >= 1) or ((value < 10) and (previous - value) >= 1)):
                                    if value < 10:
                                        log.warning(f"Battery Level is {value}%")
                                    else:
                                        log.notice(f"Battery Level is {value}%")
                                    self.BatteryLevelDwarf = value
                                    self._battery_set_at = now
                                elif stale and value != previous:
                                    log.notice(f"Battery Level is {value}%")
                                    self.BatteryLevelDwarf = value
                                    self._battery_set_at = now
                            # notify Charging state (user-confirmed
                            # Sep 2026, real overnight test - plugging
                            # in an external battery pack for the Mini
                            # around 35% flipped this from 1 to 2, with
                            # nothing pushed at all while it stays the
                            # same - "1"=not charging, "2"=charging,
                            # confirmed against the actual action taken
                            # at that exact timestamp, not guessed from
                            # the protocol alone). Real-time, event-
                            # driven - much faster than polling
                            # GET_DEVICE_STATE_INFO's own ChargingState
                            # sub-message for the same fact.
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_CHARGE):
                                ComResWithInt_message_message = base__pb2.ComResWithInt()
                                ComResWithInt_message_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_NOTIFY_CHARGE")
                                log.debug(f"receive request response value >> {ComResWithInt_message_message.value}")
                                value = ComResWithInt_message_message.value
                                self.IsChargingDwarf = (value == 2)
                                log.notice(f"Charging: {self.IsChargingDwarf} (raw value {value})")
                            # CMD_NOTIFY_TEMPERATURE 15243
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_TEMPERATURE):
                                ResNotifyTemperature_message = notify.Temperature()
                                ResNotifyTemperature_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding TEMPERATURE ")
                                log.debug(f"receive request temperature value >> {ResNotifyTemperature_message.temperature}")
                                log.debug(f">> {getErrorCodeValueName(ResNotifyTemperature_message.code)}")
                                value = ResNotifyTemperature_message.temperature
                                # This 5deg threshold used to gate BOTH the
                                # log line AND the stored value itself - so
                                # a device whose temperature just happened
                                # to stay within one 5deg band (e.g. the
                                # Mini, which can have less thermal swing
                                # than the D3) would never update at all
                                # from the UI's point of view, even though
                                # self.TemperatureLevelDwarf is already a
                                # per-instance attribute (one WebSocketClient
                                # per physical device, so this was never a
                                # cross-device sharing bug - just a
                                # threshold hiding fresh-but-small changes).
                                # Now: always store the latest value (so
                                # get_client_status() / the UI is never
                                # stale), only THROTTLE the noisy log line.
                                if not _plausible_temperature(value):
                                    log.debug(f"Temperature {value} ignored (not measured yet)")
                                else:
                                    if (self.TemperatureLevelDwarf is None or abs(self.TemperatureLevelDwarf - value) >= 5):
                                       log.notice(f"Temperature is {value}°C - {(value*9/5)+32}°F")
                                    self.TemperatureLevelDwarf = value
                            # CMD_NOTIFY_CMOS_TEMPERATURE 15292 - camera sensor temperature
                            # (as opposed to CMD_NOTIFY_TEMPERATURE above, which is the
                            # device's general/ambient temperature). One notification per
                            # camera (camera_type: 0=tele, 1=wide).
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_CMOS_TEMPERATURE):
                                ResNotifyCmosTemperature_message = notify.CmosTemperature()
                                ResNotifyCmosTemperature_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_NOTIFY_CMOS_TEMPERATURE")
                                log.debug(f"receive cmos temperature value >> {ResNotifyCmosTemperature_message.temperature}")
                                log.debug(f"receive camera_type >> {ResNotifyCmosTemperature_message.camera_type}")
                                cam_type = ResNotifyCmosTemperature_message.camera_type
                                cam_label = "Wide" if cam_type == 1 else "Tele"
                                if (ResNotifyCmosTemperature_message.HasField("temperature")
                                        and _plausible_temperature(ResNotifyCmosTemperature_message.temperature)):
                                    value = ResNotifyCmosTemperature_message.temperature
                                    previous = self.CmosTemperatureDwarf.get(cam_type)
                                    if previous is None or abs(previous - value) >= 5:
                                       log.notice(f"{cam_label} Camera Sensor Temperature is {value}°C - {(value*9/5)+32}°F")
                                       self.CmosTemperatureDwarf[cam_type] = value
                            # CMD_NOTIFY_GENERAL_INT_PARAM = 15264 (CAMERA_PARAMS module, 15).
                            # V3: "push" mechanism for reading camera parameters (there's no
                            # dedicated GET command in this module). The firmware broadcasts
                            # the current value of each parameter (exposure, gain, etc.,
                            # identified by param_id) on every mode/tech change and on every
                            # setting change. We simply cache them here; see
                            # perform_read_exposure_v3()/perform_read_gain_v3() in
                            # dwarf_utils.py for reading it on the caller's side.
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_GENERAL_INT_PARAM):
                                GeneralIntParam_message = notify.GeneralIntParam()
                                GeneralIntParam_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_NOTIFY_GENERAL_INT_PARAM")
                                log.debug(f"receive param_id >> {hex(GeneralIntParam_message.param_id)}")
                                log.debug(f"receive mode >> {GeneralIntParam_message.mode}")
                                log.debug(f"receive value >> {GeneralIntParam_message.value}")
                                self.cameraParamsDwarf[GeneralIntParam_message.param_id] = {
                                    "mode": GeneralIntParam_message.mode,
                                    "value": GeneralIntParam_message.value,
                                }

                            # CMD_NOTIFY_STREAM_TYPE 15234
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_STREAM_TYPE):
                                ResNotifyStreamType_message = notify.StreamType()
                                ResNotifyStreamType_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_NOTIFY_STREAM_TYPE ")
                                log.debug(f"receive request Stream type (RTSP , JPEG) >> {ResNotifyStreamType_message.stream_type}")
                                log.debug(f"receive request Camera value >> {ResNotifyStreamType_message.cam_id}")
                                cameraId = ResNotifyStreamType_message.cam_id
                                value = ResNotifyStreamType_message.stream_type
                                # Per-camera tracking (User-requested, Sep
                                # 2026): self.StreamTypeDwarf used to be a
                                # SINGLE shared field overwritten by
                                # whichever camera (tele/wide) last sent a
                                # notification - so if tele reported RTSP
                                # and wide later reported JPEG, tele's
                                # value was silently lost. Now tracked per
                                # camera in self.StreamTypeByCamera
                                # ({0: tele, 1: wide}), with
                                # StreamTypeDwarf kept in sync to the LAST
                                # update for backward compatibility with
                                # any existing caller reading that single
                                # field.
                                previous = self.StreamTypeByCamera.get(cameraId)
                                if (previous is None or previous != value):
                                  if (value == 1):
                                    log.notice(f"Dwarf Stream Video Type is RTSP for {'Wide_Angle' if cameraId == 1 else 'Tele Photo'}.")
                                  elif (value == 2):
                                    log.notice(f"Dwarf Stream Video Type is JPEG for {'Wide_Angle' if cameraId == 1 else 'Tele Photo'}.")
                                  else :
                                    log.notice("Dwarf Stream Video Type is unknown!")
                                  self.StreamTypeByCamera[cameraId] = value
                                  self.StreamTypeDwarf = value
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_SDCARD_INFO):
                                ResNotifySDcardInfo_message = notify.StorageInfo()
                                ResNotifySDcardInfo_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding CMD_NOTIFY_SDCARD_INFO")
                                # V3 : StorageInfo n'a plus de champ 'code' (supprime par rapport
                                # a l'ancien ResNotifySDcardInfo). Champs restants inchanges.
                                log.debug(f"receive storage_type >> {ResNotifySDcardInfo_message.storage_type}")
                                log.debug(f"receive is_valid >> {ResNotifySDcardInfo_message.is_valid}")
                                availableSizeDwarf = ResNotifySDcardInfo_message.available_size
                                totalSizeDwarf = ResNotifySDcardInfo_message.total_size
                                # notify ?
                                if (self.totalSizeDwarf is None or (self.availableSizeDwarf - availableSizeDwarf) >= 10 or ((availableSizeDwarf < 10) and (self.availableSizeDwarf - availableSizeDwarf) >= 1)):
                                   if availableSizeDwarf < 10:
                                       log.warning(f"Available Space: {availableSizeDwarf}/{totalSizeDwarf} GB")
                                   else:
                                       log.notice(f"Available Space: {availableSizeDwarf}/{totalSizeDwarf} GB")
                                   self.availableSizeDwarf = availableSizeDwarf
                                   self.totalSizeDwarf = totalSizeDwarf
                            # CMD_NOTIFY_FOCUS 15257
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_FOCUS):
                                ResNotifyFocus_message = notify.FocusPosition()
                                ResNotifyFocus_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding FOCUS ")
                                # V3: the field is now called 'pos' (previously 'focus').
                                log.debug(f"receive request focus value >> {ResNotifyFocus_message.pos}")
                                value = ResNotifyFocus_message.pos
                                # notify ?
                                if (self.FocusValueDwarf is None or self.FocusValueDwarf != value):
                                   log.notice(f"Focus Position is {value}")
                                   self.FocusValueDwarf = value
                            # CMD_NOTIFY_RGB_STATE 15221
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_RGB_STATE):
                                ResNotifyRgbState_message = notify.RgbState()
                                ResNotifyRgbState_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding RGB STATE ")
                                value = ResNotifyRgbState_message.state
                                display_value = getPowerStateName(value)
                                log.debug(f"receive request state >> {display_value}")
                                # notify ?
                                if (self.command == protocol.CMD_RGB_POWER_OPEN_RGB or self.command == protocol.CMD_RGB_POWER_CLOSE_RGB):
                                    log.success("CMD_NOTIFY_RGB_STATE received >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK TOOGLE RGB INDICATOR", value)
                                if (self.RgbIndStateDwarf is None or self.RgbIndStateDwarf != value):
                                   log.notice(f"RGB Indicator is {display_value}")
                                   self.RgbIndStateDwarf = value
                            # CMD_NOTIFY_POWER_IND_STATE 15222
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_POWER_IND_STATE):
                                ResNotifyPowerIndState_message = notify.PowerIndState()
                                ResNotifyPowerIndState_message.ParseFromString(WsPacket_message.data)
                                log.debug("Decoding POWER IND ")
                                log.debug(f"receive request state >> {getPowerStateName(ResNotifyPowerIndState_message.state)} ")
                                value = ResNotifyPowerIndState_message.state
                                # notify ?
                                if (self.command == protocol.CMD_RGB_POWER_POWERIND_ON or self.command == protocol.CMD_RGB_POWER_POWERIND_OFF):
                                    log.success("CMD_NOTIFY_POWER_IND_STATE received >> EXIT")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK TOOGLE POWER INDICATOR", value)
                                if (self.PowerIndStateDwarf is None or self.PowerIndStateDwarf != value):
                                   log.notice(f"Power Indicator is {getPowerStateName(value)}")
                                   self.PowerIndStateDwarf = value
                            # CMD_ASTRO_CHECK_IF_RESTACKABLE 11032 (megastack check)
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_CHECK_IF_RESTACKABLE):
                                ResIsImageStackable_message = astro.ResIsImageStackable()
                                ResIsImageStackable_message.ParseFromString(WsPacket_message.data)
                                self.last_restack_check = ResIsImageStackable_message
                                code = ResIsImageStackable_message.code
                                missing = len(ResIsImageStackable_message.need_dark_frame_info)
                                log.debug(f"Decoding CMD_ASTRO_CHECK_IF_RESTACKABLE code {code}, dark frames needed: {missing}")
                                if code != protocol.OK:
                                    log.error(f"Error CMD_ASTRO_CHECK_IF_RESTACKABLE CODE {getErrorCodeValueName(code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_ASTRO_CHECK_IF_RESTACKABLE", code)
                                else:
                                    log.success("Success CMD_ASTRO_CHECK_IF_RESTACKABLE")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CMD_ASTRO_CHECK_IF_RESTACKABLE", code)
                            # CMD_ASTRO_START_RESTACK 11035 (megastack start)
                            elif (WsPacket_message.cmd==CMD_ASTRO_START_RESTACK):
                                ResRepostprocess_message = astro.ResRepostprocess()
                                ResRepostprocess_message.ParseFromString(WsPacket_message.data)
                                self.last_restack_start = ResRepostprocess_message
                                code = ResRepostprocess_message.code
                                log.debug(f"Decoding CMD_ASTRO_START_RESTACK code {code} result_dir {ResRepostprocess_message.result_dir}")
                                if code != protocol.OK:
                                    log.error(f"Error CMD_ASTRO_START_RESTACK CODE {getErrorCodeValueName(code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_ASTRO_START_RESTACK", code)
                                else:
                                    log.success(f"Success CMD_ASTRO_START_RESTACK: {ResRepostprocess_message.result_dir}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CMD_ASTRO_START_RESTACK", code)
                            # CMD_ASTRO_STOP_RESTACKED 11036 (megastack stop, ReqStopRepostprocess):
                            # its reply decoded as a ComResponse (its code only)
                            elif (WsPacket_message.cmd==protocol.CMD_ASTRO_STOP_RESTACKED):
                                ComResponse_message = base__pb2.ComResponse()
                                ComResponse_message.ParseFromString(WsPacket_message.data)
                                code = ComResponse_message.code
                                self.last_restack_stop = code
                                log.debug(f"Decoding CMD_ASTRO_STOP_RESTACKED code {code}")
                                if code != protocol.OK:
                                    log.error(f"Error CMD_ASTRO_STOP_RESTACKED CODE {getErrorCodeValueName(code)}")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.ERROR, "Error CMD_ASTRO_STOP_RESTACKED", code)
                                else:
                                    log.success("Success CMD_ASTRO_STOP_RESTACKED")
                                    await self.result_receive_messages(self.command, WsPacket_message.cmd, Dwarf_Result.OK, "OK CMD_ASTRO_STOP_RESTACKED", code)
                            # CMD_NOTIFY_EXCLUSIVE_SYSTEM_IO_TASK_STATE 15261: a device task's state
                            # (megastack: TASK_ID_ASTRO_MULTI_STACK, its result_dir)
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_EXCLUSIVE_SYSTEM_IO_TASK_STATE):
                                ResNotifyTaskState_message = task_center.ResNotifyTaskState()
                                try:
                                    ResNotifyTaskState_message.ParseFromString(WsPacket_message.data)
                                except google.protobuf.message.DecodeError:
                                    log.debug("CMD_NOTIFY_EXCLUSIVE_SYSTEM_IO_TASK_STATE: not decodable")
                                else:
                                    task_id = ResNotifyTaskState_message.task_id
                                    state = ResNotifyTaskState_message.state.base_state
                                    result_dir = ResNotifyTaskState_message.param.repostprocess_task_param.result_dir or None
                                    previous = self.task_states.get(task_id)
                                    self.task_states[task_id] = {"state": state, "result_dir": result_dir, "updated": time.time()}
                                    if task_id != task_center.TASK_ID_IDLE and (previous is None or previous["state"] != state):
                                        log.notice(f"Task {task_center.TaskId.Name(task_id)}: {notify.OperationState.Name(state)}"
                                                   + (f" - {result_dir}" if result_dir else ""))
                                    if task_id != task_center.TASK_ID_IDLE and state == notify.OPERATION_STATE_RUNNING:
                                        self.active_task_id = task_id
                                    elif self.active_task_id is not None and (task_id == task_center.TASK_ID_IDLE or task_id == self.active_task_id):
                                        log.notice(f"Task {task_center.TaskId.Name(self.active_task_id)}: ended"
                                                   + (f" - {result_dir}" if result_dir else ""))
                                        self.active_task_id = None
                            # CMD_NOTIFY_ALBUM_UPDATE 15230: the album changed (media_type)
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_ALBUM_UPDATE):
                                AlbumUpdate_message = notify.AlbumUpdate()
                                AlbumUpdate_message.ParseFromString(WsPacket_message.data)
                                self.last_album_update = {"media_type": AlbumUpdate_message.media_type, "updated": time.time()}
                                log.debug(f"Album updated (media_type {AlbumUpdate_message.media_type})")
                            # CMD_NOTIFY_SWITCH_SHOOTING_MODE 15267: the shooting mode switched
                            elif (WsPacket_message.cmd==protocol.CMD_NOTIFY_SWITCH_SHOOTING_MODE):
                                SwitchShootingMode_message = notify.SwitchShootingMode()
                                SwitchShootingMode_message.ParseFromString(WsPacket_message.data)
                                self.last_shooting_mode = {
                                    "state": SwitchShootingMode_message.state,
                                    "source_mode": SwitchShootingMode_message.source_mode,
                                    "dst_mode": SwitchShootingMode_message.dst_mode,
                                    "updated": time.time(),
                                }
                                log.debug(f"Shooting mode switch: {SwitchShootingMode_message.source_mode} -> "
                                          f"{SwitchShootingMode_message.dst_mode} (state {SwitchShootingMode_message.state})")
                            # Unknown
                            elif (WsPacket_message.cmd != self.command):
                                log.info(f"Receiving command {WsPacket_message.cmd}")
                                if( WsPacket_message.type == 0):
                                    log.debug("Get Request Frame")
                                if( WsPacket_message.type == 1):
                                    log.debug("Decoding Response Request Frame")
                                    ComResponse_message = base__pb2.ComResponse()
                                    ComResponse_message.ParseFromString(WsPacket_message.data)

                                    log.debug(f"receive request response data >> {ComResponse_message.code}")
                                    log.debug(f">> {getErrorCodeValueName(ComResponse_message.code)}")

                                if( WsPacket_message.type == 2):
                                    # Purely diagnostic (user-confirmed
                                    # Sep 2026: "cette partie est plus un
                                    # log pour test et visiblement pas du
                                    # tout pertinent") - this branch only
                                    # runs when cmd matched nothing else
                                    # in this whole if/elif chain, and the
                                    # REAL AstroGotoState notifications
                                    # (CMD_NOTIFY_STATE_ASTRO_GOTO=15211)
                                    # are already handled by their own
                                    # dedicated branch earlier - so this
                                    # can never legitimately BE one.
                                    # Parsing it as AstroGotoState anyway
                                    # (as an earlier version here did) was
                                    # always a guess: it could silently
                                    # succeed with garbage field values,
                                    # or fail with a misleading "bad
                                    # UTF-8" that had nothing to do with
                                    # any actual target name - confirmed
                                    # Sep 2026 on a real cmd=16405
                                    # (ResGetDeviceStateInfo) response
                                    # that arrived here because self.
                                    # command didn't match it at that
                                    # moment, not because of anything
                                    # wrong with the notification itself.
                                    # Logged to its own .err file (user-
                                    # requested Sep 2026), not the shared
                                    # log - these can fire often on
                                    # perfectly normal traffic.
                                    log.log_unmatched_frame(f"Unmatched notification frame 2 (cmd={WsPacket_message.cmd}[{getDwarfCMDName(WsPacket_message.cmd)}], len={len(WsPacket_message.data)})")
                                    log.log_unmatched_frame(f"raw data (hex): {WsPacket_message.data.hex()}")

                                if( WsPacket_message.type == 3):
                                    # Same reasoning as type==2 above.
                                    log.log_unmatched_frame(f"Unmatched response/notification frame 3 (cmd={WsPacket_message.cmd}[{getDwarfCMDName(WsPacket_message.cmd)}], len={len(WsPacket_message.data)})")
                                    log.log_unmatched_frame(f"raw data (hex): {WsPacket_message.data.hex()}")
                        else:
                            log.debug("Ignoring Unkown Type Frames")
                    else:
                        log.debug("No Messages Rcv : close ??")
                        log.debug("Continue .....")

        except websockets.ConnectionClosedOK  as e:
            log.debug(f'Rcv: ConnectionClosedOK', e)
            pass
        except websockets.ConnectionClosedError as e:
            close_code = getattr(e.rcvd, "code", None) or getattr(e.sent, "code", None)
            if close_code == 4409:
                log.error(
                    "Dwarf closed the connection: DEVICE_OCCUPIED (close code 4409)."
                    " Another client (likely the official Dwarflab app) connected"
                    " while this session was active. Disconnect it there first."
                )
                # Same UI-surfacing mechanism as the OTHER DEVICE_OCCUPIED
                # handler below (the "refused the connection outright"
                # one) - this is the DIFFERENT case: we were already
                # connected and got kicked out mid-session, not refused
                # at connect time. Both need this set, or perform_get_
                # last_connection_error() only ever sees whichever one
                # was patched - found this gap (Sep 2026) by reviewing
                # the fix, not from an actual live report of this exact
                # case.
                self.last_connection_error = "DEVICE_OCCUPIED"
            else:
                log.error(f'Rcv: ConnectionClosedError', e)
            pass
        except asyncio.CancelledError as e:
            log.debug(f'Rcv: Cancelled', e)
            pass
        except google.protobuf.message.DecodeError as e:
            # Field-confirmed (Aug 2026): the firmware can send a string
            # field (e.g. a target_name) that isn't valid UTF-8 - protobuf
            # raises DecodeError for this. Most known cases (AstroGotoState)
            # are already caught individually above, but this is a broader
            # safety net for any other notification type that might hit the
            # same issue: log and keep the connection alive instead of
            # killing the whole receive loop over a single malformed field.
            log.warning(f"Rcv: DecodeError (likely bad UTF-8 in a string field), ignoring this message: {e}")
        except Exception as e:
            # Handle other exceptions
            log.error(f"Rcv: Unhandled exception: {e}")
            if (not self.stop_task.is_set()):
                log.debug("RCV function set stop_task.")
                self.stop_task.set()
            await asyncio.sleep(1)
        finally:
            if self.stop_task.is_set():
                 log.debug("stop Task : OK")
            else:
                 log.debug("stop Task: KO")
            if self.wait_pong:
                 log.debug("stop Pong : OK")
            else:
                 log.debug("stop Pong: KO")
            # Perform cleanup if needed
            log.info("TERMINATING Receive function.")

    async def send_message_init(self):
        # Create a protobuf message
        # Start Sending
        # V3: values verified in dwarfAlp/device_profile.py (ProtocolProfile
        # of both Dwarf3 AND Dwarf mini, both "v3" family):
        # ws_minor_version=20, ws_device_id=4. Previously 1/1 in V2.
        major_version = 1
        minor_version = 20
        device_id = 4  # V3 (Dwarf 3 / Dwarf mini)
        #self.takePhotoStarted = False
        #self.takeWidePhotoStarted = False

        if not self.websocket:
            log.error("Error No WebSocket in send_message_init")
            self.Init_Send_TeleGetSystemWorkingState = True
            return

        self.InitHostReceived = False
        self.BatteryLevelDwarf = None
        self._battery_set_at = None
        self.IsChargingDwarf = None
        self.availableSizeDwarf = None
        self.totalSizeDwarf = None
        self.TemperatureLevelDwarf = None
        self.CmosTemperatureDwarf = {}  # keyed by camera_type (0=tele, 1=wide)
        self.StreamTypeDwarf = None
        self.StreamTypeByCamera = {}  # keyed by cam_id (0=tele, 1=wide) - see CMD_NOTIFY_STREAM_TYPE handling below
        self.needsContinueShooting = False  # see CODE_ASTRO_DARK_TEMP_MISMATCH handling below - set True when the device needs an explicit CMD_ASTRO_CONTINUE_SHOOTING follow-up
        self.needsContinueShootingPhoto = False  # per-camera-type variants (user-added Sep 2026) - set/cleared independently for tele vs wide, see the CMD_ASTRO_CONTINUE_SHOOTING RUNNING handling below
        self.needsContinueShootingWide = False
        self.FocusValueDwarf = None
        self.PowerIndStateDwarf = None
        self.RgbIndStateDwarf = None
        # V3: cache of the latest CMD_NOTIFY_GENERAL_INT_PARAM received
        # (CAMERA_PARAMS module, 15). This is the "push" mechanism through
        # which the V3 firmware communicates current values (exposure,
        # gain, etc.) - there is no explicit GET command in this module,
        # unlike the V2 CAMERA_TELE module. Key = param_id (uint64),
        # value = dict {"mode": int, "value": int}. See MIGRATION_V3.md.
        self.cameraParamsDwarf = {}
        #CMD_CAMERA_TELE_GET_SYSTEM_WORKING_STATE
        WsPacket_messageTeleGetSystemWorkingState = base__pb2.WsPacket()
        ReqGetSystemWorkingState_message = camera.ReqGetSystemWorkingState()
        WsPacket_messageTeleGetSystemWorkingState.data = ReqGetSystemWorkingState_message.SerializeToString()

        WsPacket_messageTeleGetSystemWorkingState.major_version = major_version
        WsPacket_messageTeleGetSystemWorkingState.minor_version = minor_version
        WsPacket_messageTeleGetSystemWorkingState.device_id = device_id
        WsPacket_messageTeleGetSystemWorkingState.module_id = 1  # MODULE_TELEPHOTO
        WsPacket_messageTeleGetSystemWorkingState.cmd = 10039 #CMD_CAMERA_TELE_GET_SYSTEM_WORKING_STATE
        WsPacket_messageTeleGetSystemWorkingState.type = 0; #REQUEST
        WsPacket_messageTeleGetSystemWorkingState.client_id = self.client_id # "0000DAF2-0000-1000-8000-00805F9B34FB"  # ff03aa11-5994-4857-a872-b411e8a3a5e51

        #CMD_CAMERA_TELE_OPEN_CAMERA
        WsPacket_messageCameraTeleOpen = base__pb2.WsPacket()
        ReqOpenCamera_message = camera.ReqOpenCamera()
        WsPacket_messageCameraTeleOpen.data = ReqOpenCamera_message.SerializeToString()

        WsPacket_messageCameraTeleOpen.major_version = major_version
        WsPacket_messageCameraTeleOpen.minor_version = minor_version
        WsPacket_messageCameraTeleOpen.device_id = device_id
        WsPacket_messageCameraTeleOpen.module_id = 1  # MODULE_TELEPHOTO
        WsPacket_messageCameraTeleOpen.cmd = 10000 #CMD_CAMERA_TELE_OPEN_CAMERA
        WsPacket_messageCameraTeleOpen.type = 0; #REQUEST
        WsPacket_messageCameraTeleOpen.client_id = self.client_id # "0000DAF2-0000-1000-8000-00805F9B34FB"  # ff03aa11-5994-4857-a872-b411e8a3a5e51
       
        #CMD_CAMERA_WIDE_OPEN_CAMERA
        WsPacket_messageCameraWideOpen = base__pb2.WsPacket()
        ReqOpenCamera_message = camera.ReqOpenCamera()
        WsPacket_messageCameraWideOpen.data = ReqOpenCamera_message.SerializeToString()

        WsPacket_messageCameraWideOpen.major_version = major_version
        WsPacket_messageCameraWideOpen.minor_version = minor_version
        WsPacket_messageCameraWideOpen.device_id = device_id
        WsPacket_messageCameraWideOpen.module_id = 2  # MODULE_WIDEHOTO
        WsPacket_messageCameraWideOpen.cmd = 12000 #CMD_CAMERA_WIDE_OPEN_CAMERA
        WsPacket_messageCameraWideOpen.type = 0; #REQUEST
        WsPacket_messageCameraWideOpen.client_id = self.client_id # "0000DAF2-0000-1000-8000-00805F9B34FB"  # ff03aa11-5994-4857-a872-b411e8a3a5e51

        try:
            # Serialize the message to bytes and send
            # Send Command
            await asyncio.sleep(0.02)

            if (self.Init_Send_TeleGetSystemWorkingState):
                # DISABLED (Aug 2026): this legacy V2 init sequence
                # (CMD_CAMERA_TELE_GET_SYSTEM_WORKING_STATE ->
                # CMD_CAMERA_TELE_OPEN_CAMERA -> CMD_CAMERA_WIDE_OPEN_CAMERA)
                # is not part of the confirmed V3 handshake
                # (perform_enter_astro_mode/perform_enter_photo_mode -
                # SWITCH_SHOOTING_MODE/ENTER_CAMERA/SWITCH_SHOOTING_TECH) and
                # was found to race with the very first real command sent
                # right after connecting (e.g. perform_time(),
                # CMD_SYSTEM_SET_TIME): the device stayed busy with this
                # sequence long enough that the first command's response
                # timed out after 30s, forcing a reconnect - confirmed by a
                # real session log where the automatic retry (which skips
                # this block, since the flag below is already False by
                # then) succeeded in under 1s. Left commented out below in
                # case it turns out to still be needed for some other model
                # or code path.
                self.Init_Send_TeleGetSystemWorkingState = False

                # V3: CMD_GLOBAL_TASK_GET_DEVICE_STATE_INFO (16405) -
                # confirmed via network capture of the official app (Aug
                # 2026) to be sent once, early at connection init, right
                # after SET_TIME/SET_TIME_ZONE. Purely informational (the
                # shooting_mode_and_techs diagnostic - see the mode/parent/
                # tech table in dwarf_utils.py comments) - doesn't change
                # device state. Sent here (rather than as an explicit step
                # elsewhere) so every consumer of this library gets it
                # automatically, matching the official app's own behavior.
                # (SET_LOCATION is sent separately, at the connection layer
                # - see astro_dwarf_scheduler.py's start_connection()/
                # start_STA_connection(), alongside SET_TIME/SET_TIME_ZONE -
                # not here, to avoid duplicating that responsibility.)
                #
                # IMPORTANT: self.command must be set before sending, so the
                # response gets routed to its proper dedicated cmd-matched
                # branch above (the one that decodes shooting_mode_and_techs)
                # instead of falling into the generic "Unknown"/catch-all
                # branch (elif WsPacket_message.cmd != self.command) further
                # down, which blindly force-parses anything landing there as
                # notify.AstroGotoState - wrong for this response, and the
                # actual cause of a "String field had bad UTF-8" crash seen
                # in the wild before this fix (field-confirmed, Aug 2026).
                WsPacket_messageGetDeviceStateInfo = base__pb2.WsPacket()
                ReqGetDeviceStateInfo_message = task_center.ReqGetDeviceStateInfo()
                WsPacket_messageGetDeviceStateInfo.data = ReqGetDeviceStateInfo_message.SerializeToString()
                WsPacket_messageGetDeviceStateInfo.major_version = major_version
                WsPacket_messageGetDeviceStateInfo.minor_version = minor_version
                WsPacket_messageGetDeviceStateInfo.device_id = device_id
                WsPacket_messageGetDeviceStateInfo.module_id = 14  # MODULE_DEVICE_CONFIG
                WsPacket_messageGetDeviceStateInfo.cmd = 16405  # CMD_GLOBAL_TASK_GET_DEVICE_STATE_INFO
                WsPacket_messageGetDeviceStateInfo.type = 0  # REQUEST
                WsPacket_messageGetDeviceStateInfo.client_id = self.client_id
                self.command = protocol.CMD_GLOBAL_TASK_GET_DEVICE_STATE_INFO

                await self.websocket.send(WsPacket_messageGetDeviceStateInfo.SerializeToString())
                log.debug("#----------------#")
                log.debug(f"Send cmd >> {WsPacket_messageGetDeviceStateInfo.cmd}")
                log.debug(">> CMD_GLOBAL_TASK_GET_DEVICE_STATE_INFO")

                # await self.websocket.send(WsPacket_messageTeleGetSystemWorkingState.SerializeToString())
                # log.debug("#----------------#")
                # log.debug(f"Send cmd >> {WsPacket_messageTeleGetSystemWorkingState.cmd}")
                # log.debug(f">> {getDwarfCMDName(WsPacket_messageTeleGetSystemWorkingState.cmd)}")
                #
                # log.debug(f"Send type >> {WsPacket_messageTeleGetSystemWorkingState.type}")
                # log.debug(f"msg data len is >> {len(WsPacket_messageTeleGetSystemWorkingState.data)}")
                # log.debug("Sendind End ....");
                #
                # await asyncio.sleep(1)
                #
                # await self.websocket.send(WsPacket_messageCameraTeleOpen.SerializeToString())
                # log.debug("#----------------#")
                # log.debug(f"Send cmd >> {WsPacket_messageCameraTeleOpen.cmd}")
                # log.debug(f">> {getDwarfCMDName(WsPacket_messageCameraTeleOpen.cmd)}")
                #
                # log.debug(f"Send type >> {WsPacket_messageCameraTeleOpen.type}")
                # log.debug(f"msg data len is >> {len(WsPacket_messageCameraTeleOpen.data)}")
                # log.debug("Sendind End ....");
                #
                # await asyncio.sleep(1)
                #
                # await self.websocket.send(WsPacket_messageCameraWideOpen.SerializeToString())
                # log.debug("#----------------#")
                # log.debug(f"Send cmd >> {WsPacket_messageCameraWideOpen.cmd}")
                # log.debug(f">> {getDwarfCMDName(WsPacket_messageCameraWideOpen.cmd)}")
                #
                # log.debug(f"Send type >> {WsPacket_messageCameraWideOpen.type}")
                # log.debug(f"msg data len is >> {len(WsPacket_messageCameraWideOpen.data)}")
                # log.debug("Sendind End ....");

            # await asyncio.sleep(1)

            log.info("Sendind Init End ....");  

        except asyncio.CancelledError:
            log.debug("End Of Init Message Task.")
            pass
        except websockets.exceptions.ConnectionClosedError as e:
            # Field-confirmed (Aug 2026): close code 4409 with reason
            # "DEVICE_OCCUPIED" is the device's own exclusivity mechanism
            # in V3 - it closes the connection immediately if another
            # client (typically the official Dwarflab app) is already
            # connected. This replaces the V2 MASTER LOCK concept. Give a
            # clear, actionable message instead of the generic
            # "Unhandled exception" - this isn't a bug, it's the device
            # doing exactly what it's supposed to.
            close_code = getattr(e.rcvd, "code", None) or getattr(e.sent, "code", None)
            if close_code == 4409:
                log.error(
                    "Dwarf refused the connection: DEVICE_OCCUPIED (close code 4409)."
                    " Another client (likely the official Dwarflab app) is already"
                    " connected to this device. Disconnect it there first, then retry."
                )
                # Short, UI-friendly version of the same message (the
                # full one above is fine for a log line, too long for a
                # notification toast) - see last_connection_error's own
                # comment.
                self.last_connection_error = "DEVICE_OCCUPIED"
            else:
                log.error(f"Unhandled exception 1a: {e}")
            self.Init_Send_TeleGetSystemWorkingState = True
        except Exception as e:
            # Handle other exceptions
            log.error(f"Unhandled exception 1a: {e}")
            self.Init_Send_TeleGetSystemWorkingState = True
        finally:
            # Perform cleanup if needed
            log.info("TERMINATING Sending init function.")

    async def send_message(self, message, command, type_id, module_id):
        # Create a protobuf message
        # Start Sending
        # V3: same values as send_message_init above (see the comment
        # there for the source: dwarfAlp/device_profile.py).
        major_version = 1
        minor_version = 20
        device_id = 4  # V3 (Dwarf 3 / Dwarf mini)
        self.target_name = ""
        self.message = message
        self.command = command
        self.module_id = type_id
        self.type_id = module_id
        self.toDoSetExpMode = False
        self.toDoSetExp = False
        self.toDoSetGain = False
        self.toDoSetWideExpMode = False
        self.toDoSetWideExp = False
        self.toDoSetWideGain = False

        if not self.websocket:
            log.error("Error No WebSocket in send_message")
            self.Init_Send_TeleGetSystemWorkingState = True
            return

        # reset time out
        self.reset_timeout = True

        # Special Command ASTRO CAPTURE ENDING
        # Special Command ASTRO CAPTURE ENDING RESTART
        # Special Command ASTRO WIDE CAPTURE ENDING
        # Special Command ASTRO WIDE CAPTURE ENDING RESTART
        if isinstance(message, str):
            if message == "ASTRO CAPTURE ENDING RESTART":
                self.RestartAstroCapture = True
                self.command = protocol.CMD_ASTRO_STOP_CAPTURE_RAW_LIVE_STACKING
                return
            if message == "ASTRO WIDE CAPTURE ENDING RESTART":
                self.RestartAstroWideCapture = True
                self.command = protocol.CMD_ASTRO_STOP_WIDE_CAPTURE_LIVE_STACKING
                return
            if message == "ASTRO CAPTURE ENDING" and self.AstroCapture:
                log.info("TERMINATING Sending empty function.")
                self.command = protocol.CMD_ASTRO_STOP_CAPTURE_RAW_LIVE_STACKING
                return
            if message == "ASTRO WIDE CAPTURE ENDING" and self.AstroWideCapture:
                log.info("TERMINATING Sending empty function.")
                self.command = protocol.CMD_ASTRO_STOP_WIDE_CAPTURE_LIVE_STACKING
                return
            elif ( message == "ASTRO CAPTURE ENDING"):
                await self.result_receive_messages(protocol.CMD_ASTRO_STOP_CAPTURE_RAW_LIVE_STACKING, protocol.CMD_NOTIFY_STATE_CAPTURE_RAW_LIVE_STACKING, Dwarf_Result.WARNING, "ASTRO CAPTURE NOT STARTED", -1)
                return
            elif ( message == "ASTRO WIDE CAPTURE ENDING"):
                await self.result_receive_messages(protocol.CMD_ASTRO_STOP_WIDE_CAPTURE_LIVE_STACKING, protocol.CMD_NOTIFY_STATE_WIDE_CAPTURE_RAW_LIVE_STACKING, Dwarf_Result.WARNING, "ASTRO WIDE CAPTURE NOT STARTED",-1)
                return
            else:
                raise RuntimeError(f"Unknown Message String")

        # SEND COMMAND
        WsPacket_message = base__pb2.WsPacket()
        WsPacket_message.data = self.message.SerializeToString()

        WsPacket_message.major_version = major_version
        WsPacket_message.minor_version = minor_version
        WsPacket_message.device_id = device_id
        WsPacket_message.module_id = module_id
        WsPacket_message.cmd = command 
        WsPacket_message.type = type_id;
        WsPacket_message.client_id = self.client_id # "0000DAF2-0000-1000-8000-00805F9B34FB"  # ff03aa11-5994-4857-a872-b411e8a3a5e51
       
        try:
            # Serialize the message to bytes and send
            # Send Command
            # not for a motor stop: the motor keeps turning until it gets it
            if command != protocol.CMD_STEP_MOTOR_STOP:
                await asyncio.sleep(get_param_lib("send_delay"))

            await self.websocket.send(WsPacket_message.SerializeToString())
            log.info("#----------------#")
            log.info(f"Send cmd >> {WsPacket_message.cmd}")
            log.info(f">> {getDwarfCMDName(WsPacket_message.cmd)}")
            log.info("#----------------#")

            # Special GOTO  DSO or SOLAR save Target Name to verifiy is GOTO is success
            if ((self.command == protocol.CMD_ASTRO_START_GOTO_DSO) or (self.command == protocol.CMD_ASTRO_START_GOTO_SOLAR_SYSTEM)):
                self.target_name = self.message.target_name

            # Special CALIBRATION
            if (self.command == protocol.CMD_ASTRO_START_CALIBRATION):
                self.stopcalibration = False

            # Special EQ Solving
            if (self.command == protocol.CMD_ASTRO_START_EQ_SOLVING):
                self.startEQSolving = False

            # Special ASTRO START or STOP CAPTURE
            # CMD_ASTRO_START_TELE_MOSAIC added (user-reported Sep 2026,
            # real hardware: Mosaic session stopped early by the DEVICE
            # ITSELF - low battery - and our own perform_waitEndAstro
            # Photo()/AstroCapture-gated ending logic misread that
            # legitimate stop as "ASTRO CAPTURE NOT STARTED" instead of
            # a genuine end, because Mosaic's OWN start command was
            # missing from this flag-setting check entirely - it only
            # worked when WE ourselves later sent the explicit STOP
            # command (11006, shared with normal capture), which DOES
            # set this flag as a side effect, masking the bug whenever
            # the ending was self-initiated rather than device-
            # initiated). Mosaic's own ending flow reuses the same
            # CMD_ASTRO_STOP_CAPTURE_RAW_LIVE_STACKING/CMD_NOTIFY_STATE_
            # CAPTURE_RAW_LIVE_STACKING pair as normal capture (confirmed
            # in that same real log) - no Mosaic-specific stop command
            # exists, so no further change was needed on the stop side.
            if ( self.command == protocol.CMD_ASTRO_START_CAPTURE_RAW_LIVE_STACKING or self.command == protocol.CMD_ASTRO_STOP_CAPTURE_RAW_LIVE_STACKING
                 or self.command == protocol.CMD_ASTRO_START_TELE_MOSAIC):
                self.AstroCapture = True

            # Special ASTRO START or STOP CAPTURE
            if ( self.command == protocol.CMD_ASTRO_START_WIDE_CAPTURE_LIVE_STACKING or self.command == protocol.CMD_ASTRO_STOP_WIDE_CAPTURE_LIVE_STACKING):
                self.AstroWideCapture = True

            # Special CMD_CAMERA_TELE_SET_EXP_MODE
            if (self.command == protocol.CMD_CAMERA_TELE_SET_EXP_MODE):
                self.toDoSetExpMode = True

            # Special CMD_CAMERA_TELE_SET_EXP
            if (self.command == protocol.CMD_CAMERA_TELE_SET_EXP):
                self.toDoSetExp = True

            # Special CMD_CAMERA_TELE_SET_GAIN
            if (self.command == protocol.CMD_CAMERA_TELE_SET_GAIN):
                self.toDoSetGain = True

            # Special CMD_CAMERA_WIDE_SET_EXP_MODE
            if (self.command == protocol.CMD_CAMERA_WIDE_SET_EXP_MODE):
                self.toDoSetWideExpMode = True

            # Special CMD_CAMERA_WIDE_SET_EXP
            if (self.command == protocol.CMD_CAMERA_WIDE_SET_EXP):
                self.toDoSetWideExp = True

            # Special CMD_CAMERA_WIDE_SET_GAIN
            if (self.command == protocol.CMD_CAMERA_WIDE_SET_GAIN):
                self.toDoSetWideGain = True

            log.debug(f"Send type >> {WsPacket_message.type}")
            log.debug(f"Send message >> {self.message}")
            log.debug(f"msg data len is >> {len(WsPacket_message.data)}")
            log.debug("Sendind End ....");  

        except Exception as e:
            # Handle other exceptions
            log.error(f"Unhandled exception 1b: {e}")
            self.Init_Send_TeleGetSystemWorkingState = True
        finally:
            # Perform cleanup if needed
            log.info("TERMINATING Sending function.")


    async def message_init(self):
        try:
            log.debug("message_init start Class.")
            result = False
            count = 0
            max = 30
            await asyncio.sleep(0.02)
            while not (self.start_client and self.websocket) and count < max:
                await asyncio.sleep(1)
                count += 1

            if self.start_client and self.websocket:
                result = True
                log.debug("message_init init Class.")
                #self.message_init_task()
                self.message_init_task = asyncio.create_task(self.send_message_init())
                await self.message_init_task
                log.debug("message_init end Class.")
        except asyncio.CancelledError:
            log.debug("End Of Init Message Task 2.")
            pass
        except Exception as e:
            # Handle other exceptions
            log.error(f"Unhandled exception 1c: {e}")
        finally:
            # Perform cleanup if needed
            log.info("TERMINATING message_init function.")

    async def start(self):
        try:
            result = False  
            self.ErrorConnection = False
            #asyncio.set_event_loop(asyncio.new_event_loop())
            #ping_timeout=self.ping_interval_task+2
            log.debug(f"ping_interval : {self.ping_interval_task}")
            self.start_client = False
            self.stop_client = False
            self.stop_task.clear();
            async with websockets.client.connect(self.uri, ping_interval=None, extra_headers=[("Accept-Encoding", "gzip"), ("Sec-WebSocket-Extensions", "permessage-deflate")]) as websocket:
                try:
                    self.websocket = websocket
                    if self.websocket:
                        log.info(f"Connected to {self.uri}")
                        log.info("------------------")

                    # Start the task to receive messages
                    #self.receive_task = asyncio.ensure_future(self.receive_messages())
                    self.receive_task = asyncio.create_task(self.receive_messages())

                    # Start the periodic task to send pings
                    #self.ping_task = asyncio.ensure_future(self.send_ping_periodically())
                    self.ping_task = asyncio.create_task(self.send_ping_periodically())

                    # Start the periodic task to abort all task after timeout
                    self.abort_tasks = asyncio.create_task(self.abort_tasks_timeout(self.abort_timeout))

                    self.start_client = True
                    await self.result_receive_messages("Connection", "Connection", Dwarf_Result.OK, "Dwarf Connection OK", 0)

                    # Send a unique message to the server
                    try:
                        log.debug("Wait End of Current Tasks.")
                        # For python 11
                        #async with asyncio.TaskGroup() as tg:
                        #    self.receive_task = tg.create_task(self.receive_messages())
                        #    self.ping_task = tg.create_task(self.send_ping_periodically())

                        #print(f"Both tasks have completed now: {self.receive_task.result()}, {self.ping_task.result()}")
                        #await self.abort_tasks_timeout(30)

                        results = await asyncio.gather( 
                            self.receive_task,
                            self.ping_task,
                            self.abort_tasks,
                            return_exceptions=True
                        ) 
                        log.debug(results)
                        log.debug("End of Current Tasks.")

                        # get the exception #raised by a task

                        try:
                            self.receive_task.result()
                            self.ping_task.result()
                            self.abort_tasks.result()

                        except Exception as e:
                            log.error(f"Exception occurred in the Gather try block: {e}")

                        log.debug("End of Current Tasks Results.")

                    except Exception as e:
                        self.stop_client = True
                        log.error(f"Exception occurred in the try block: {e}")

                except Exception as e:
                    self.stop_client = True
                    log.error(f"Exception occurred in the 2nd try block: {e}")
        except Exception as e:
            self.stop_client = True
            log.error(f"unknown exception with error: {type(e).__name__}: {e!r}")
            self.ErrorConnection = True
            await self.result_receive_messages("Connection", "Connection", Dwarf_Result.ERROR, "Error Connection", -1)

        finally:
            if self.start_client:
                await self.disconnect()
            else:
                self.stop_client = True
                self.websocket = False
            if not self.ErrorConnection:
                await self.result_notification_messages("Connection", "Connection", Dwarf_Result.DISCONNECTED, "Disconnected", -1)

    async def disconnect(self):
        # Signal the ping and receive functions to stop
        log.info("DISCONNECT function set stop_task.")
        self.stop_task.set()
        self.task.cancel()

        # Cancel the ping task when the client is done
        if self.ping_task:
            log.debug("Closing Ping Task ....")
            self.ping_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                try:
                    await self.ping_task
                except Exception as e:
                    log.error(f"unknown exception with error: {type(e).__name__}: {e!r}")

        # Cancel the receive task when the client is done
        if self.receive_task:
            log.debug("Closing Receive Task ....")
            self.receive_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                try:
                    await self.receive_task
                except Exception as e:
                    log.error(f"unknown exception with error: {type(e).__name__}: {e!r}")

        # Cancel the abort task when the client is done
        if self.abort_tasks:
            log.debug("Closing Abort Task ....")
            self.abort_tasks.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                try:
                    await self.abort_tasks
                except Exception as e:
                    log.error(f"unknown exception with error: {type(e).__name__}: {e!r}")

        # Close the WebSocket connection explicitly
        if self.start_client:
            if self.websocket: #and self.websocket.open:
                log.debug("Closing Socket ....")
                try:
                    if self.websocket.open:
                        await self.websocket.close()
                        log.debug("WebSocket connection closed.")
                    else:
                        log.debug("WebSocket was already closed.")
                except websockets.ConnectionClosedOK  as e:
                    log.error(f'Close: ConnectionClosedOK', e)
                    pass
                except websockets.ConnectionClosedError as e:
                    log.error(f'Close: ConnectionClosedError', e)
                    pass
                except Exception as e:
                    log.error(f"unknown exception with error: {type(e).__name__}: {e!r}")

            self.start_client = False
            self.stop_client = True
            self.websocket = False
            log.info("WebSocket Terminated.")

        log.notice("WebSocketClient Terminated.")
        self.Init_Send_TeleGetSystemWorkingState = True

    def run(self):
        self.task = asyncio.create_task(self.start())

#--------------------------------------
# Run the client
#--------------------------------------
async def start_socket(uri=None, client_id=None, ping_interval_task=10):
    global client_instance
    result = True

    if uri is None or client_id is None:
        data_config = dwarf_python_api.get_config_data.get_config_data()
        if uri is None:
            uri = data_config['ip']
        if client_id is None:
            client_id = data_config['client_id']

    if uri and client_id:
        websocket_uri = ws_uri(uri)

        log.info(f"Try Connect to {websocket_uri} for {client_id}")

        try:
            # Create an instance of WebSocketClient
            client_instance = WebSocketClient(asyncio.get_event_loop(), websocket_uri, client_id, ping_interval_task)
            client_instance.initialize_once()
            log.debug("WebSocket Client init Once.")

            # Call the start method to initiate the WebSocket connection and tasks
            client_instance.run() # Ensure the run method is called
            log.debug("WebSocket Client run.")

            return result;

        except asyncio.CancelledError:
            log.debug("start_socket cancelled Error.")
            # Perform any cleanup here if necessary

        except Exception as e:
            # Handle any errors that may occur during the close operation
            log.error(f"Unknown Error closing : {e}")
            pass  # Ignore this exception, it's expected during clean-up

    return False;

async def send_message_init():
    global client_instance

    result = False
    try:
        if client_instance:
            log.debug("WebSocket Client Message Init Start.")
            task_init = client_instance.message_init()
            await task_init  # Ensure the task is awaited
            log.debug("WebSocket Client init Message Start.")

            if not client_instance:
                log.debug("WebSocket Client Terminated.")
            log.debug("WebSocket Client End.")
            return result;

    except asyncio.CancelledError:
        log.debug("start_socket cancelled Error.")
        # Perform any cleanup here if necessary

    except Exception as e:
        # Handle any errors that may occur during the close operation
        log.error(f"Unknown Error closing : {e}")
        pass  # Ignore this exception, it's expected during clean-up

    return False;

async def send_socket(message, command, type_id, module_id):
    global client_instance

    result = False
    try:
        if client_instance:
            log.debug("WebSocket Client Send Start.")
            await client_instance.send_message(message, command, type_id, module_id)
            result = True
        log.debug("WebSocket Client Send End.")
    except KeyboardInterrupt:
        log.info("KeyboardInterrupt received. Stopping gracefully 1.")
    return result


#--------------------------------------
# Calling Functions
#--------------------------------------
# Run the asyncio event loop in a background thread
def _filter_benign_connection_reset(loop, context):
    """asyncio's ProactorEventLoop (Windows' default) can raise a bare
    ConnectionResetError ([WinError 10054]) from its own internal
    _call_connection_lost callback when the remote end (the Dwarf) has
    already forcibly closed the TCP connection - this is asyncio's OWN
    housekeeping trying to gracefully shutdown() a socket the OS already
    tore down, dispatched via an asyncio Handle - not something our
    code's try/except can ever catch, since it never passes through our
    call stack at all. Purely cosmetic noise: the connection is already
    gone either way by the time this fires. Silence it at DEBUG instead
    of letting Python's default handler print a scary-looking traceback
    for a condition that isn't actionable - everything else still goes
    through the normal default handler."""
    exception = context.get("exception")
    if isinstance(exception, ConnectionResetError):
        log.debug(f"Ignoring benign ConnectionResetError during loop teardown: {context.get('message')}")
        return
    loop.default_exception_handler(context)


def run_event_loop(loop):
    asyncio.set_event_loop(loop)
    loop.set_exception_handler(_filter_benign_connection_reset)
    loop.run_forever()

async def flush_queue_for_command_id(queue, queue_lock, cmd_send):
    temp_items = []
    flushed = 0

    async with queue_lock:
        try:
            while True:
                msg = queue.get_nowait()
                if msg.get("cmd_send") == cmd_send:
                    flushed += 1  # discard
                else:
                    temp_items.append(msg)  # keep
        except asyncio.QueueEmpty:
            pass

        # Restore only unrelated messages in original order
        for msg in temp_items:
            await queue.put(msg)

    log.debug(f"Flushed {flushed} message(s) with ID={cmd_send}")

async def get_result_with_timeout(queue, timeout = 30):

    elapsed_time = 0
    step_timeout = 1
    while elapsed_time < timeout:
        try:
            # Attempt to get a result from the queue in small intervals
            result = await asyncio.wait_for(queue.get(), step_timeout)
            return result
        except asyncio.TimeoutError:
            elapsed_time += step_timeout
            log.debug(f"Waiting for result... {elapsed_time}/{timeout} seconds elapsed.")
        except KeyboardInterrupt:
            # Handle KeyboardInterrupt separately
            log.debug("KeyboardInterrupt received. Stopping gracefully 5.")
            pass  # Ignore this exception, it's expected during clean-up
        except Exception as e:
            # Handle other exceptions
            log.error(f"TIMEOUT: Unhandled exception: {e}")

    result_timeout = { 'result' : Dwarf_Result.WARNING, 'message' : {f"No result after {timeout} seconds."}, 'code': ERROR_TIMEOUT}
    log.warning(f"No result after {timeout} seconds.")
    return result_timeout
 
async def init_socket():
    global client_instance, event_loop, event_loop_thread

    result = False

    try:

        if not client_instance :
            event_loop = asyncio.new_event_loop()
            event_loop_thread = threading.Thread(target=run_event_loop, args=(event_loop,))
            event_loop_thread.start()

        if not client_instance or not client_instance.start_client:

            future = asyncio.run_coroutine_threadsafe(start_socket(), event_loop)

            # Wait for the start_socket coroutine to finish
            future.result()  # This blocks until start_socket completes

            log.debug(f"client_instance {client_instance}")
            if client_instance:
                log.debug("WebSocket Client init Queue.")
                result_cnx = asyncio.run_coroutine_threadsafe(get_result_with_timeout(client_instance.result_queue), event_loop).result()

                log.debug("WebSocket Client result Queue.")
                log.debug(f"Result : init_socket")
                log.debug(f"Result : {result_cnx}")
                if isinstance(result_cnx, dict) and 'code' in result_cnx:
                    if result_cnx['result'] == Dwarf_Result.DISCONNECTED:
                        log.error("Error WebSocket Disconnected.")
                        stop_event_loop()
                        result = False
                    elif result_cnx['result'] == Dwarf_Result.ERROR:
                        log.error("Error WebSocket Connection.")
                        stop_event_loop()
                        result = False
                    else:
                        result = result_cnx['code']
                elif isinstance(result_cnx, int):
                    result = result_cnx

            if client_instance and (result is not False):
                future = asyncio.run_coroutine_threadsafe(send_message_init(), event_loop)

                # Wait for the send_message_init coroutine to finish
                future.result()  # This blocks until send_message_init completes

                log.debug(f"client_instance {client_instance}")

                log.debug("WebSocket Client init Queue.")
                result_cnx = asyncio.run_coroutine_threadsafe(get_result_with_timeout(client_instance.result_queue), event_loop).result()

                log.debug("WebSocket Client result Queue.")
                log.debug(f"Result : init_socket")
                log.debug(f"Result : {result_cnx}")
                if isinstance(result_cnx, dict) and 'code' in result_cnx:
                    if result_cnx['result'] == Dwarf_Result.DISCONNECTED:
                        log.error("Error WebSocket Disconnected.")
                        stop_event_loop()
                        result = False
                    elif result_cnx['result'] == Dwarf_Result.ERROR:
                        log.error("Error WebSocket Connection.")
                        stop_event_loop()
                        result = False
                    elif result_cnx['result'] == Dwarf_Result.WARNING and result_cnx['code'] == ERROR_SLAVEMODE:
                        log.error("Can't send command , SLAVE MODE detected.")
                        # PRESERVED (was collapsed to False): callers that
                        # need to tell "another client holds the connection"
                        # apart from a generic failure/timeout - e.g.
                        # perform_is_camera_actually_busy() treating this as
                        # "probably busy" rather than "unknown" - need the
                        # real code, not just a bare False. `is not False`
                        # (the existing check in every perform_*() caller)
                        # still treats this as a failure either way, since
                        # ERROR_SLAVEMODE (-15) is not the False singleton -
                        # this change is additive, no existing caller's
                        # behavior changes.
                        result = ERROR_SLAVEMODE
                    elif result_cnx['result'] == Dwarf_Result.WARNING and result_cnx['code'] == ERROR_TIMEOUT:
                        log.error("command TIMEOUT.")
                        result = ERROR_TIMEOUT
                    elif result_cnx['result'] == Dwarf_Result.WARNING:
                        log.error("command error: {result_cnx['message']}")
                        result = False
                    else:
                        result = result_cnx['code']
                elif isinstance(result_cnx, int):
                    result = result_cnx

            log.info(f"Result : {result}")

    except KeyboardInterrupt:
        # Handle KeyboardInterrupt separately
        log.debug("KeyboardInterrupt received. Stopping gracefully 2.")
        pass  # Ignore this exception, it's expected during clean-up
    return result

async def send_socket_message(message, command, type_id, module_id):
    global client_instance, event_loop

    result = False

    try:
        if client_instance:

            # flush the queue for this message
            await flush_queue_for_command_id(client_instance.result_queue, client_instance.result_queue_locked, command)

            # Call the send function
            future = asyncio.run_coroutine_threadsafe(send_socket(message, command, type_id, module_id), client_instance.task.get_loop())
            
            # Wait for the send_socket coroutine to finish
            future.result()  # This blocks until send_socket completes

            log.debug(f"client_instance {client_instance}")
            if client_instance:
                notification_result = True
                while notification_result:
                    notification_result = False
                    log.debug("WebSocket Client wait Queue.")
                    future_cnx = asyncio.run_coroutine_threadsafe(get_result_with_timeout(client_instance.result_queue, get_param_lib("command_timeout")), event_loop)

                    while not future_cnx.done():
                        # Check every short interval for task completion or interruption
                        time.sleep(0.1)  # Small sleep to allow for other tasks
                        #  client_instance.result_queue.put(result_interrupt)

                    result_cnx = future_cnx.result()

                    log.debug("WebSocket Client connect Queue.")
                    log.debug(f"Result : send_socket")
                    log.debug(f"Result : {result_cnx}")
                       
                    if isinstance(result_cnx, dict) and 'code' in result_cnx:
                        if result_cnx['result'] == Dwarf_Result.DISCONNECTED:
                            log.error("Error WebSocket Disconnected.")
                            stop_event_loop()
                            result = False
                        elif result_cnx['result'] == Dwarf_Result.WARNING and result_cnx['code'] == ERROR_SLAVEMODE:
                            log.error("Can't send command , SLAVE MODE detected.")
                            # PRESERVED (was collapsed to False) - see the
                            # matching comment on the init_socket path above.
                            result = ERROR_SLAVEMODE
                        elif result_cnx['result'] == Dwarf_Result.WARNING and result_cnx['code'] == ERROR_TIMEOUT:
                            log.error("command TIMEOUT.")
                            result = ERROR_TIMEOUT
                        elif result_cnx['result'] == Dwarf_Result.WARNING:
                            log.error("command error: {result_cnx['message']}")
                            result = False
                        else:
                            result = result_cnx['code']
                            # test if it is a notification so we will continue (Astro photo)
                            if result == 0 and isinstance(result_cnx, dict) and 'notification' in result_cnx:
                                log.debug("Notification Received : continue loop.")
                                notification_result = result_cnx['notification']
                            # test if command received corresponds to possible command sent
                            elif result == 0 and process_command(result_cnx['cmd_send'], result_cnx['cmd_recv']) is None:
                                log.info("Ignore Frame Received : continue loop.")
                                notification_result = True

                    elif isinstance(result_cnx, int):
                        result = result_cnx

            log.info(f"Result : {result}")

            #reset Command to avoid new message for it
            if client_instance:
                client_instance.command = None

    except KeyboardInterrupt:
        # Handle KeyboardInterrupt separately
        log.debug("KeyboardInterrupt received. Stopping gracefully 3.")
        log.warning("Operation interrupted by the user (CTRL+C).")
        result = ERROR_INTERRUPTED
        pass  # Ignore this exception, it's expected during clean-up
    return result

def stop_event_loop():
    global client_instance, event_loop, event_loop_thread

    if event_loop:
        # Stop the event loop
        event_loop.call_soon_threadsafe(event_loop.stop)
        event_loop_thread.join()  # Ensure the event loop thread is properly joined
        log.debug("Event loop and thread stopped.")
        client_instance = None

#--------------------------------------
# External Functions
#--------------------------------------
# Store previous values
previous_values = {}

def get_client_status():
    global previous_values
 
    if client_instance is None:
        return json.dumps({"error": "Dwarf is not connected"})

    status = {
        "HostMode": client_instance.InitHostReceived,
        "CurrentTargetName": client_instance.currentTargetName,
        "takePhotoStarted": client_instance.takePhotoStarted,
        "takeWidePhotoStarted": client_instance.takeWidePhotoStarted,
        "AstroCapture": client_instance.AstroCapture,
        "AstroWideCapture": client_instance.AstroWideCapture,
        "startEQSolving": client_instance.startEQSolving,
        "takePhotoCount": client_instance.takePhotoCount,
        "takePhotoStacked": client_instance.takePhotoStacked,
        "takeMosaicCount": client_instance.takeMosaicCount,
        "takeMosaicStacked": client_instance.takeMosaicStacked,
        "takeWidePhotoCount": client_instance.takeWidePhotoCount,
        "takeWidePhotoStacked": client_instance.takeWidePhotoStacked,
        "ErrorConnection": client_instance.ErrorConnection,
        "BatteryLevelDwarf": client_instance.BatteryLevelDwarf,
        "availableSizeDwarf": client_instance.availableSizeDwarf,
        "totalSizeDwarf": client_instance.totalSizeDwarf,
        "TemperatureLevelDwarf": client_instance.TemperatureLevelDwarf,
        "CmosTemperatureDwarf": client_instance.CmosTemperatureDwarf,
        "StreamTypeDwarf": client_instance.StreamTypeDwarf,
        "StreamTypeByCamera": client_instance.StreamTypeByCamera,
        "needsContinueShooting": client_instance.needsContinueShooting,
        "eqAziErr": client_instance.eqAziErr,
        "eqAltErr": client_instance.eqAltErr,
        "FocusValueDwarf": client_instance.FocusValueDwarf,
        "PowerIndicatorDwarf": client_instance.PowerIndStateDwarf,
        "RgbIndicatorDwarf": client_instance.RgbIndStateDwarf,
        "CameraParamsDwarf": client_instance.cameraParamsDwarf,
        # Same reasoning as dwarf_session_socket.py's own get_client_
        # status() - see that one's own comment on IsCharging. Prefers
        # IsChargingDwarf (CMD_NOTIFY_CHARGE, real-time/event-driven,
        # user-confirmed Sep 2026 against an actual plug-in event) over
        # the ResGetDeviceStateInfo poll (only refreshed at health_
        # check's own cadence) when both are available.
        "IsCharging": (
            client_instance.IsChargingDwarf
            if client_instance.IsChargingDwarf is not None
            else (
                bool(client_instance.last_device_state_info.device_state_info.charging_state.state)
                if client_instance.last_device_state_info is not None
                else None
            )
        ),
    }

    # Detect changes
    new_values = {}
    has_new_values = False

    for key, value in status.items():
        if key not in previous_values or previous_values[key] != value:
            new_values[key] = value
            has_new_values = True

    # Update previous values
    previous_values = status.copy()

    # Include change indicators in response
    response = {
        "hasNewValues": has_new_values,
        "fullStatus": status,
        "newValues": new_values
    }

    return response

def get_camera_param_v3(param_id):
    """V3: reads the last known value (pushed by the firmware via
    CMD_NOTIFY_GENERAL_INT_PARAM) for a given param_id of the
    CAMERA_PARAMS module (15). Returns a dict {"mode": int, "value": int}
    or None if this param_id hasn't been received yet (mode not entered
    yet, or notification not yet arrived).

    There's no explicit GET command in this module in V3 (confirmed by
    network capture of the official app): reading goes through this cache
    passively fed by notifications, not through an active request like
    perform_get_camera_setting() in V2.
    """
    if client_instance is None:
        return None
    return client_instance.cameraParamsDwarf.get(param_id)

def connect_socket(message, command, type_id, module_id):
    global client_instance

    result = True
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)  # Set this loop as the current loop

    try:
        if not client_instance or not client_instance.start_client:
            result = loop.run_until_complete(init_socket()) #asyncio.run(init_socket())

        if client_instance and (result is not False):
            result = loop.run_until_complete(send_socket_message(message, command, type_id, module_id)) #asyncio.run(send_socket_message(message, command, type_id, module_id))
    except KeyboardInterrupt:
        # Handle KeyboardInterrupt separately
        result = False
        log.debug("KeyboardInterrupt received. Stopping gracefully 4.")
        pass  # Ignore this exception, it's expected during clean-up

    finally:
        # Close the event loop gracefully
        loop.close()

    return result

def disconnect_socket():
    global client_instance, event_loop, event_loop_thread

    # To disconnect the client explicitly
    if client_instance and hasattr(client_instance, 'task'):
        future = asyncio.run_coroutine_threadsafe(client_instance.disconnect(), client_instance.task.get_loop())
        log.notice("Disconnect signal sent to the client instance.")
        try:
            future.result(timeout=5)  # bounded wait - avoid hanging forever on exit
        except concurrent.futures.TimeoutError:
            log.warning("Disconnect did not complete within 5s (device unreachable or slow WS close handshake) - forcing shutdown anyway.")
            future.cancel()
        except Exception as e:
            log.warning(f"Disconnect raised an exception, forcing shutdown anyway: {e}")
        stop_event_loop()
    else:
        log.warning("Client not started")


