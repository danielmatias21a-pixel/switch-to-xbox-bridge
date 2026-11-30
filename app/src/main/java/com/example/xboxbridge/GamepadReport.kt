package com.example.xboxbridge

import android.view.KeyEvent
import android.view.MotionEvent

/**
 * Estado del gamepad virtual y el descriptor HID que lo describe.
 *
 * Formato del input report (ID 1, 7 bytes SIN contar el report ID, que lo
 * antepone el stack de Bluetooth):
 *   [0] botones 1-8   [1] botones 9-16
 *   [2] X  [3] Y  [4] Z  [5] Rz   (int8 con signo, -127..127)
 *   [6] hat switch en el nibble bajo (0-7 = direcciones, 8 = suelto) + 4 bits de relleno
 */
class GamepadReport {

    companion object {
        const val REPORT_ID: Int = 1
        const val REPORT_SIZE = 7
        private const val HAT_NEUTRAL = 8

        val DESCRIPTOR = byteArrayOf(
            0x05, 0x01,                   // Usage Page (Generic Desktop)
            0x09, 0x05,                   // Usage (Game Pad)
            0xA1.toByte(), 0x01,          // Collection (Application)
            0x85.toByte(), REPORT_ID.toByte(), //   Report ID (1)
            0x05, 0x09,                   //   Usage Page (Button)
            0x19, 0x01,                   //   Usage Minimum (1)
            0x29, 0x10,                   //   Usage Maximum (16)
            0x15, 0x00,                   //   Logical Minimum (0)
            0x25, 0x01,                   //   Logical Maximum (1)
            0x75, 0x01,                   //   Report Size (1)
            0x95.toByte(), 0x10,          //   Report Count (16)
            0x81.toByte(), 0x02,          //   Input (Data, Var, Abs)
            0x05, 0x01,                   //   Usage Page (Generic Desktop)
            0x09, 0x01,                   //   Usage (Pointer)
            0xA1.toByte(), 0x00,          //   Collection (Physical)
            0x09, 0x30,                   //     Usage (X)
            0x09, 0x31,                   //     Usage (Y)
            0x09, 0x32,                   //     Usage (Z)
            0x09, 0x35,                   //     Usage (Rz)
            0x15, 0x81.toByte(),          //     Logical Minimum (-127)
            0x25, 0x7F,                   //     Logical Maximum (127)
            0x75, 0x08,                   //     Report Size (8)
            0x95.toByte(), 0x04,          //     Report Count (4)
            0x81.toByte(), 0x02,          //     Input (Data, Var, Abs)
            0xC0.toByte(),                //   End Collection
            0x09, 0x39,                   //   Usage (Hat switch)
            0x15, 0x00,                   //   Logical Minimum (0)
            0x25, 0x07,                   //   Logical Maximum (7)
            0x35, 0x00,                   //   Physical Minimum (0)
            0x46, 0x3B, 0x01,             //   Physical Maximum (315)
            0x65, 0x14,                   //   Unit (Degrees)
            0x75, 0x04,                   //   Report Size (4)
            0x95.toByte(), 0x01,          //   Report Count (1)
            0x81.toByte(), 0x42,          //   Input (Data, Var, Abs, Null State)
            0x65, 0x00,                   //   Unit (None)
            0x75, 0x04,                   //   Report Size (4)
            0x95.toByte(), 0x01,          //   Report Count (1)
            0x81.toByte(), 0x01,          //   Input (Const) - relleno
            0xC0.toByte()                 // End Collection
        )
    }

    // El hat debe arrancar en "suelto" (8). Con 0 la TV vería la cruceta
    // pulsada hacia ARRIBA de forma permanente.
    private val bytes = ByteArray(REPORT_SIZE).also { it[6] = HAT_NEUTRAL.toByte() }

    fun snapshot(): ByteArray = bytes.copyOf()

    /** Devuelve true si la tecla corresponde a un botón que mapeamos. */
    fun setButton(keyCode: Int, pressed: Boolean): Boolean {
        val bit = when (keyCode) {
            KeyEvent.KEYCODE_BUTTON_A -> 0
            KeyEvent.KEYCODE_BUTTON_B -> 1
            KeyEvent.KEYCODE_BUTTON_X -> 2
            KeyEvent.KEYCODE_BUTTON_Y -> 3
            KeyEvent.KEYCODE_BUTTON_L1 -> 4
            KeyEvent.KEYCODE_BUTTON_R1 -> 5
            KeyEvent.KEYCODE_BUTTON_L2 -> 6
            KeyEvent.KEYCODE_BUTTON_R2 -> 7
            KeyEvent.KEYCODE_BUTTON_SELECT -> 8
            KeyEvent.KEYCODE_BUTTON_START -> 9
            KeyEvent.KEYCODE_BUTTON_THUMBL -> 10
            KeyEvent.KEYCODE_BUTTON_THUMBR -> 11
            KeyEvent.KEYCODE_BUTTON_MODE -> 12
            else -> return false
        }
        val index = bit / 8
        val mask = 1 shl (bit % 8)
        val current = bytes[index].toInt()
        bytes[index] = (if (pressed) current or mask else current and mask.inv()).toByte()
        return true
    }

    fun updateAxes(event: MotionEvent) {
        bytes[2] = scaleAxis(event.getAxisValue(MotionEvent.AXIS_X))
        bytes[3] = scaleAxis(event.getAxisValue(MotionEvent.AXIS_Y))
        bytes[4] = scaleAxis(event.getAxisValue(MotionEvent.AXIS_Z))
        bytes[5] = scaleAxis(event.getAxisValue(MotionEvent.AXIS_RZ))
        val hat = computeHat(
            event.getAxisValue(MotionEvent.AXIS_HAT_X),
            event.getAxisValue(MotionEvent.AXIS_HAT_Y)
        )
        bytes[6] = (hat and 0x0F).toByte()
    }

    private fun scaleAxis(value: Float): Byte =
        (value * 127f).toInt().coerceIn(-127, 127).toByte()

    private fun computeHat(hatX: Float, hatY: Float): Int = when {
        hatY < -0.5f && hatX > 0.5f -> 1
        hatY < -0.5f && hatX < -0.5f -> 7
        hatY < -0.5f -> 0
        hatY > 0.5f && hatX > 0.5f -> 3
        hatY > 0.5f && hatX < -0.5f -> 5
        hatY > 0.5f -> 4
        hatX > 0.5f -> 2
        hatX < -0.5f -> 6
        else -> HAT_NEUTRAL
    }
}
