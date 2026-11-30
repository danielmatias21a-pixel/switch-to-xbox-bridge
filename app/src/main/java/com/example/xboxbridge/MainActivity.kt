package com.example.xboxbridge

import android.Manifest
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothHidDevice
import android.bluetooth.BluetoothHidDeviceAppQosSettings
import android.bluetooth.BluetoothHidDeviceAppSdpSettings
import android.bluetooth.BluetoothProfile
import android.content.pm.PackageManager
import android.os.Bundle
import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat

class MainActivity : AppCompatActivity() {

    companion object {
        private const val PERMISSION_REQUEST_CODE = 1001
        private const val REPORT_ID: Byte = 1

        // Descriptor HID: le dice al host (la TV) qué forma tiene nuestro
        // "control": 16 botones + 4 ejes (X,Y,Z,Rz) + un hat switch (cruceta).
        // Esto es lo primero que probablemente necesitemos ajustar si la TV
        // no reconoce bien los botones.
        val HID_REPORT_DESCRIPTOR = byteArrayOf(
            0x05, 0x01,
            0x09, 0x05,
            0xA1.toByte(), 0x01,
            0x85.toByte(), REPORT_ID,
            0x05, 0x09,
            0x19, 0x01,
            0x29, 0x10,
            0x15, 0x00,
            0x25, 0x01,
            0x75, 0x01,
            0x95.toByte(), 0x10,
            0x81.toByte(), 0x02,
            0x05, 0x01,
            0x09, 0x01,
            0xA1.toByte(), 0x00,
            0x09, 0x30,
            0x09, 0x31,
            0x09, 0x32,
            0x09, 0x35,
            0x15, 0x81.toByte(),
            0x25, 0x7F,
            0x75, 0x08,
            0x95.toByte(), 0x04,
            0x81.toByte(), 0x02,
            0xC0.toByte(),
            0x09, 0x39,
            0x15, 0x00,
            0x25, 0x07,
            0x35, 0x00,
            0x46, 0x3B, 0x01,
            0x65, 0x14,
            0x75, 0x04,
            0x95.toByte(), 0x01,
            0x81.toByte(), 0x42,
            0x65, 0x00,
            0x75, 0x04,
            0x95.toByte(), 0x01,
            0x81.toByte(), 0x01,
            0xC0.toByte()
        )
    }

    private lateinit var statusText: TextView

    private var hidDevice: BluetoothHidDevice? = null
    private var hostDevice: BluetoothDevice? = null

    // 7 bytes: [botones bajo][botones alto][X][Y][Z][Rz][hat+padding]
    private val report = ByteArray(7)

    private val serviceListener = object : BluetoothProfile.ServiceListener {
        override fun onServiceConnected(profile: Int, proxy: BluetoothProfile) {
            if (profile == BluetoothProfile.HID_DEVICE) {
                hidDevice = proxy as BluetoothHidDevice
                registerHidApp()
            }
        }

        override fun onServiceDisconnected(profile: Int) {
            hidDevice = null
        }
    }

    private val hidCallback = object : BluetoothHidDevice.Callback() {
        override fun onAppStatusChanged(pluggedDevice: BluetoothDevice?, registered: Boolean) {
            runOnUiThread {
                statusText.text = if (registered)
                    "Listo. Empareja la TV con este teléfono por Bluetooth."
                else
                    "No se pudo registrar el perfil HID."
            }
        }

        override fun onConnectionStateChanged(device: BluetoothDevice?, state: Int) {
            if (state == BluetoothProfile.STATE_CONNECTED) {
                hostDevice = device
                runOnUiThread { statusText.text = "Conectado a: ${device?.name ?: device?.address}" }
            } else if (state == BluetoothProfile.STATE_DISCONNECTED) {
                hostDevice = null
                runOnUiThread { statusText.text = "Desconectado. Esperando conexión..." }
            }
        }

        override fun onGetReport(device: BluetoothDevice?, type: Byte, id: Byte, bufferSize: Int) {
            hidDevice?.replyReport(device, type, id, report)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        statusText = findViewById(R.id.statusText)

        if (ContextCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_CONNECT)
            != PackageManager.PERMISSION_GRANTED
        ) {
            ActivityCompat.requestPermissions(
                this, arrayOf(Manifest.permission.BLUETOOTH_CONNECT), PERMISSION_REQUEST_CODE
            )
        } else {
            initBluetooth()
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int, permissions: Array<out String>, grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == PERMISSION_REQUEST_CODE &&
            grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
        ) {
            initBluetooth()
        } else {
            statusText.text = "Se necesita el permiso de Bluetooth para continuar."
        }
    }

    private fun initBluetooth() {
        statusText.text = "Registrando perfil Bluetooth HID..."
        val adapter = BluetoothAdapter.getDefaultAdapter()
        adapter?.getProfileProxy(this, serviceListener, BluetoothProfile.HID_DEVICE)
    }

    private fun registerHidApp() {
        val sdp = BluetoothHidDeviceAppSdpSettings(
            "Switch Pro Bridge",
            "Puente de Switch Pro Controller a perfil de gamepad",
            "SwitchBridge",
            0x08.toByte(), // Subclase "Gamepad" dentro de Peripheral (spec Bluetooth HID)
            HID_REPORT_DESCRIPTOR
        )
        val qos = BluetoothHidDeviceAppQosSettings(
            BluetoothHidDeviceAppQosSettings.SERVICE_BEST_EFFORT,
            800, 9, 0, 11250, 11250
        )
        hidDevice?.registerApp(sdp, null, qos, mainExecutor, hidCallback)
    }

    private fun isGamepadDevice(device: InputDevice?): Boolean {
        val sources = device?.sources ?: return false
        return (sources and InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD ||
            (sources and InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (isGamepadDevice(event.device) && event.repeatCount == 0) {
            val pressed = event.action == KeyEvent.ACTION_DOWN
            if (setButton(event.keyCode, pressed)) {
                sendReport()
                return true
            }
        }
        return super.dispatchKeyEvent(event)
    }

    override fun dispatchG
