package com.example.xboxbridge

import android.Manifest
import android.bluetooth.BluetoothAdapter
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import android.widget.Button
import android.widget.TextView
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat

/**
 * Lee el mando físico (los eventos de input solo llegan a la Activity con foco)
 * y reenvía cada cambio al [HidBridgeService], que es quien habla con la TV.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var statusText: TextView
    private lateinit var controllerText: TextView

    private val report = GamepadReport()
    private var lastControllerId = -1

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { onPermissionsResult() }

    private val discoverableLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        // resultCode = segundos de visibilidad concedidos, o RESULT_CANCELED (0).
        if (result.resultCode <= 0) statusText.text = "No se activó la visibilidad Bluetooth."
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        statusText = findViewById(R.id.statusText)
        controllerText = findViewById(R.id.controllerText)
        findViewById<Button>(R.id.discoverableButton).setOnClickListener { requestDiscoverable() }
        findViewById<Button>(R.id.stopButton).setOnClickListener {
            stopService(Intent(this, HidBridgeService::class.java))
            finish()
        }

        val missing = requiredPermissions().filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isEmpty()) startBridge() else permissionLauncher.launch(missing.toTypedArray())
    }

    override fun onStart() {
        super.onStart()
        statusText.text = HidBridgeService.lastStatus
        HidBridgeService.statusListener = { statusText.text = it }
    }

    override fun onStop() {
        HidBridgeService.statusListener = null
        super.onStop()
    }

    override fun onDestroy() {
        // Si el usuario cierra la app (no una simple recreación por rotación),
        // paramos el servicio: su onDestroy() llama a unregisterApp() y después
        // closeProfileProxy(), lo que además devuelve al teléfono el rol HID Host.
        if (isFinishing) stopService(Intent(this, HidBridgeService::class.java))
        super.onDestroy()
    }

    // ---------------------------------------------------------------- permisos / arranque

    private fun requiredPermissions(): List<String> {
        val list = mutableListOf<String>()
        // En Android < 12 BLUETOOTH_CONNECT no existe: pedirlo devolvía siempre
        // "denegado" y la app nunca arrancaba en esos teléfonos.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            list += Manifest.permission.BLUETOOTH_CONNECT
            list += Manifest.permission.BLUETOOTH_ADVERTISE // para ACTION_REQUEST_DISCOVERABLE
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            list += Manifest.permission.POST_NOTIFICATIONS // notificación del servicio (opcional)
        }
        return list
    }

    private fun hasPermission(permission: String) =
        ContextCompat.checkSelfPermission(this, permission) == PackageManager.PERMISSION_GRANTED

    private fun onPermissionsResult() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            !hasPermission(Manifest.permission.BLUETOOTH_CONNECT)
        ) {
            statusText.text = "Se necesita el permiso de Bluetooth (dispositivos cercanos)."
            return
        }
        startBridge()
    }

    private fun startBridge() {
        ContextCompat.startForegroundService(this, Intent(this, HidBridgeService::class.java))
    }

    /**
     * Hace visible el teléfono SIN salir de la app (diálogo del sistema). Si en
     * vez de esto el usuario va a Ajustes > Bluetooth, nuestra app pasa a segundo
     * plano y Android puede anular el registro HID justo cuando la TV conecta.
     */
    private fun requestDiscoverable() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            !hasPermission(Manifest.permission.BLUETOOTH_ADVERTISE)
        ) {
            permissionLauncher.launch(arrayOf(Manifest.permission.BLUETOOTH_ADVERTISE))
            return
        }
        discoverableLauncher.launch(
            Intent(BluetoothAdapter.ACTION_REQUEST_DISCOVERABLE)
                .putExtra(BluetoothAdapter.EXTRA_DISCOVERABLE_DURATION, 120)
        )
    }

    // ---------------------------------------------------------------- input del mando

    private fun isGamepadDevice(device: InputDevice?): Boolean {
        val sources = device?.sources ?: return false
        return (sources and InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD ||
            (sources and InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK
    }

    private fun showController(device: InputDevice) {
        if (device.id == lastControllerId) return
        lastControllerId = device.id
        controllerText.text = "Mando: %s (VID %04X / PID %04X)".format(
            device.name, device.vendorId, device.productId
        )
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val device = event.device
        if (isGamepadDevice(device)) {
            showController(device)
            if (event.action == KeyEvent.ACTION_DOWN || event.action == KeyEvent.ACTION_UP) {
                val pressed = event.action == KeyEvent.ACTION_DOWN
                if (report.setButton(event.keyCode, pressed)) {
                    if (event.repeatCount == 0) sendReport()
                    return true
                }
            }
        }
        return super.dispatchKeyEvent(event)
    }

    override fun dispatchGenericMotionEvent(event: MotionEvent): Boolean {
        val device = event.device
        if (isGamepadDevice(device) && event.action == MotionEvent.ACTION_MOVE) {
            showController(device)
            report.updateAxes(event)
            sendReport()
            return true
        }
        return super.dispatchGenericMotionEvent(event)
    }

    private fun sendReport() {
        HidBridgeService.instance?.sendReport(report.snapshot())
    }
}
