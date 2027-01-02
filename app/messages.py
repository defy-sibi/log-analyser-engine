"""Error codes and the messages pilots see. Written for the pilot, shown as is."""
from __future__ import annotations

MESSAGES: dict[str, str] = {
    # upload
    "NO_FILE": "Choose a .bin or .ulg log file to upload.",
    "NOT_BIN": "Upload an ArduPilot log (.bin) or a PX4 log (.ulg).",
    "TOO_LARGE": "Logs up to {max_mb} MB are supported.",
    "NOT_DATAFLASH": "This file isn't an ArduPilot (.bin) or PX4 (.ulg) flight log.",
    "RATE_LIMITED": "Too many uploads from your network. Try again in an hour.",
    "BUSY": "The analyser is busy. Try again in a minute.",
    # upload, when DJI logs are accepted too
    "NO_FILE_DJI": "Choose a .bin, .ulg or DJI .txt log file to upload.",
    "NOT_BIN_DJI": "Upload an ArduPilot log (.bin), a PX4 log (.ulg) or a DJI flight record (.txt). "
                   "DJI's .DAT files aren't supported.",
    "NOT_DATAFLASH_DJI": "This file isn't an ArduPilot (.bin), PX4 (.ulg) or DJI (.txt) flight log.",
    # report access
    "NOT_FOUND": "This report doesn't exist or has expired.",
    "NOT_READY": "This report is still being prepared.",
    "FEEDBACK_DISABLED": "Feedback isn't enabled.",
    "UNKNOWN_CHECK": "That check isn't in this report.",
    # payment
    "LOCKED": "This report hasn't been unlocked yet.",
    "PAYMENT_PENDING": "Your payment is still being processed. Reload this page in a few minutes.",
    "PAYMENT_UNAVAILABLE": "We couldn't reach the payment service. Please try again in a minute.",
    "BUYER_STATE": "Choose your state. It has to be on the GST invoice.",
    "BUYER_GSTIN": "That GSTIN isn't valid. Check it, or leave it blank.",
    "BUYER_BUSINESS": "For an invoice with your GSTIN, also fill in the business name and address.",
    "BUYER_LETTERS": "Please use English letters for the name and address.",
    # jobs
    "UNSUPPORTED_VEHICLE": "This looks like a {vehicle} log. Defy supports multicopters only, on ArduCopter or PX4.",
    "DJI_UNAVAILABLE": "DJI logs are encrypted, and DJI's service didn't unlock this one. Please upload it again in a few minutes.",
    "DJI_TOO_NEW": "This DJI log uses a newer format than we can read yet.",
    "PARSE_FAILED": "We couldn't read this log. It may be corrupted.",
    "NO_FLIGHT": "The drone was never armed in this log.",
    "TIMEOUT": "Analysis took too long. Try a shorter log.",
    "OUT_OF_MEMORY": "This log is too large to analyse right now.",
    "NOT_STARTED": "We couldn't start the analysis. Please upload the log again in a few minutes.",
    "INTERRUPTED": "The server restarted during analysis. Please upload again.",
    "INTERNAL": "Something went wrong on our side. Please try again.",
}


def message(code: str, dji: bool = False, **kw) -> str:
    if dji and f"{code}_DJI" in MESSAGES:
        code = f"{code}_DJI"
    text = MESSAGES.get(code, MESSAGES["INTERNAL"])
    try:
        return text.format(**kw)
    except KeyError:
        return text.replace("{vehicle}", "unsupported vehicle's").replace("{max_mb}", "100")
