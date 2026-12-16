# AgriGantry measurement data

This directory holds versioned evidence from hardware testing. Keep a raw
capture separate from a processed export, and use filenames that retain the
test date, machine configuration, and capture label.

## Layout

| Path | Contents |
| --- | --- |
| `encoder/arduino_exports/` | CSV summaries created by `Firmware/scripts/export_encoder_readings.ps1`. |
| `encoder/scope_exports/` | Manually exported oscilloscope CSV files. Keep each one paired by timestamp/label with its Arduino summary. |
| `manual_calibration/` | Operator-selected Mega panel trials (`panel-jog-*.csv`) with signed XYZ pulse totals, motion commands, taught endpoints and pump gate timing. New recordings include the selected seeder or water `stage` and the age in milliseconds of the XYZ sample attached to each operator marker. |

The PlatformIO `log2file` monitor filter continues to write fresh raw serial
captures to `Firmware/logs/`. The exporter reads the newest capture there and
writes the smaller, shareable encoder summary into this archive.

Do not state that a current iCL test has no physical drift based only on a
commanded-pulse count. Record the tape/reference observation separately. The
future encoder implementation will add measured feedback fields to the same
evidence trail.

