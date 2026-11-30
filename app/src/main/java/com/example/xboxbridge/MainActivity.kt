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
import android.widget.ScrollView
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
    private lateinit var logText: TextView
    private lateinit var logScroll: ScrollView

    private val report = GamepadReport()
    private var lastControllerId = -1

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { results ->
        HidBridgeService.appendLog(
            "Permisos: " + results.entries.joinToString { "${it.key.substringAfterLast('.')}=${if (it.value) "OK" else "DENEGADO"}" }
        )
        refreshUi()
        onPermissionsResult()
    }

    private val discoverableLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        // resultCode = segundos de visibilidad concedidos, o RESULT_CANCELED (0).
        HidBridgeService.appendLog(
            if (result.resultCode > 0) "Visibilidad concedida: ${result.resultCode} s"
            else "Visibilidad Bluetooth rechazada/cancelada"
        )
        refreshUi()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        statusText = findViewById(R.id.statusText)
        controllerText = findViewById(R.id.controllerText)
        logText = findViewById(R.id.logText)
        logScroll = findViewById(R.id.logScroll)
        findViewById<Button>(R.id.discoverableButton).setOnClickListener { requestDiscoverable() }
        findViewById<Button>(R.id.restartButton).setOnClickListener { restartBridge() }
        findViewById<Button>(R.id.stopButton).setOnClickListener {
            stopService(Intent(this, HidBridgeService::class.java))
            finish()
        }

        val missing = requiredPermissions().filterNot { hasPermission(it) }
        if (missing.isEmpty()) startBridge() else permissionLauncher.launch(missing.toTypedArray())
    }

    override fun onStart() {
        super.onStart()
        HidBridgeService.uiListener = { refreshUi() }
        refreshUi()
    }

    override fun onStop() {
        HidBridgeService.uiListener = null
        super.onStop()
    }

    override fun onDestroy() {
        // Si el usuario cierra la app (no una simple recreación), paramos el
        // servicio: su onDestroy() llama a unregisterApp() y luego closeProfileProxy(),
        // lo que además devuelve al teléfono el rol HID Host.
        if (isFinishing) stopService(Intent(this, HidBridgeService::class.java))
        super.onDestroy()
    }

    private fun refreshUi() {
        statusText.text = HidBridgeService.lastStatus
        logText.text = HidBridgeService.logText()
        logScroll.post { logScroll.fullScroll(ScrollView.FOCUS_DOWN) }
    }

    // ---------------------------------------------------------------- permisos / arranque

    private fun requiredPermissions(): List<String> {
        val list = mutableListOf<String>()
        // En Android < 12 estos permisos no existen (pedirlos devuelve "denegado").
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            list += Manifest.permission.BLUETOOTH_CONNECT   // registerApp(), connect(), sendReport()
            list += Manifest.permission.BLUETOOTH_ADVERTISE // ACTION_REQUEST_DISCOVERABLE
            list += Manifest.permission.BLUETOOTH_SCAN      // solo diagnóstico: leer el modo de escaneo
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            list += Manifest.permission.POST_NOTIFICATIONS  // notificación del servicio (opcional)
        }
        return list
    }

    private fun hasPermission(permission: String) =
        ContextCompat.checkSelfPermission(this, permission) == PackageManager.PERMISSION_GRANTED

    private fun onPermissionsResult() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            !hasPermission(Manifest.permission.BLUETOOTH_CONNECT)
        ) {
            statusText.text = "Se necesita el permiso \"Dispositivos cercanos\" para continuar."
            return
        }
        if (HidBridgeService.instance == null) startBridge()
    }

    private fun startBridge() {
        HidBridgeService.appendLog("Arrancando servicio del puente...")
        ContextCompat.startForegroundService(this, Intent(this, HidBridgeService::class.java))
    }

    private fun restartBridge() {
        HidBridgeService.appendLog("Reinicio manual del puente")
        stopService(Intent(this, HidBridgeService::class.java))
        // Damos tiempo al stack a terminar unregisterApp() (que reactiva el HID Host
        // de forma asíncrona) antes de volver a registrar.
        statusText.postDelayed({ startBridge() }, 1500)
    }

    /**
     * Hace visible el teléfono SIN salir de la app (diálogo del sistema). Si en
     * vez de esto el usuario va a Ajustes > Bluetooth, nuestra app pasa a segundo
     * plano.
     */
    private fun requestDiscoverable() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            !hasPermission(Manifest.permission.BLUETOOTH_ADVERTISE)
        ) {
            permissionLauncher.launch(arrayOf(Manifest.permission.BLUETOOTH_ADVERTISE))
            return
        }
        if (HidBridgeService.instance?.isRegistered() != true) {
            HidBridgeService.appendLog(
                "AVISO: haciendo visible SIN el perfil HID registrado; la TV no verá un mando."
            )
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
        controllerText.text = "Mando físico: %s (VID %04X / PID %04X)".format(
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
