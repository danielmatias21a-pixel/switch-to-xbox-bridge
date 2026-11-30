package com.example.xboxbridge

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothClass
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothHidDevice
import android.bluetooth.BluetoothHidDeviceAppQosSettings
import android.bluetooth.BluetoothHidDeviceAppSdpSettings
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import androidx.core.content.IntentCompat
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Servicio en primer plano que mantiene registrado el perfil Bluetooth HID Device.
 *
 * ¿Por qué un servicio y no la Activity? El HidDeviceService de Android
 * (AOSP, packages/modules/Bluetooth) anula automáticamente el registro de la
 * app HID en cuanto su proceso deja de ser "visible" (importance > VISIBLE).
 * Un foreground service mantiene al proceso en importance FOREGROUND_SERVICE,
 * que sí está por debajo de ese corte.
 *
 * Todo lo que pasa queda en un log en pantalla (y en logcat, tag "HidBridge")
 * para poder diagnosticar en el teléfono sin adb.
 */
@SuppressLint("MissingPermission") // La Activity solo arranca el servicio con BLUETOOTH_CONNECT concedido.
class HidBridgeService : Service() {

    companion object {
        private const val TAG = "HidBridge"
        private const val CHANNEL_ID = "hid_bridge"
        private const val NOTIFICATION_ID = 1
        private const val CONNECT_FALLBACK_DELAY_MS = 2500L
        private const val REGISTER_WATCHDOG_MS = 8000L
        private const val MAX_LOG_LINES = 60

        /**
         * Atributo SDP "HIDDeviceSubclass": usa el mismo formato que el byte
         * "minor device class" del Class of Device. Gamepad = 0b0000_10_00 = 0x08.
         *
         * OJO: NO usar BluetoothHidDevice.SUBCLASS2_GAMEPAD. En AOSP vale 0x02 (sin
         * desplazar), y el stack copia el byte tal cual al registro SDP, así que la
         * TV veía un subclass inválido/"sin categoría" en vez de "Gamepad".
         */
        private const val SDP_SUBCLASS_GAMEPAD: Byte = 0x08

        /** Instancia viva (o null). La Activity la usa para enviar reports. */
        @Volatile
        var instance: HidBridgeService? = null
            private set

        @Volatile
        var lastStatus: String = "Servicio no iniciado"
            private set

        private val logLines = ArrayDeque<String>()
        private val timeFormat = SimpleDateFormat("HH:mm:ss", Locale.US)

        /** Se invoca en el hilo principal cada vez que cambia el estado o el log. */
        var uiListener: (() -> Unit)? = null

        fun logText(): String = synchronized(logLines) { logLines.joinToString("\n") }

        internal fun appendLog(line: String) {
            Log.i(TAG, line)
            synchronized(logLines) {
                logLines.addLast("${timeFormat.format(Date())}  $line") // timeFormat no es thread-safe: dentro del lock
                while (logLines.size > MAX_LOG_LINES) logLines.removeFirst()
            }
        }
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val bluetoothManager by lazy { getSystemService(BluetoothManager::class.java) }

    private var hidDevice: BluetoothHidDevice? = null
    private var registered = false
    private var hostDevice: BluetoothDevice? = null
    private var lastReport: ByteArray = GamepadReport().snapshot()

    private val registerWatchdog = Runnable {
        if (!registered) {
            setStatus(
                "El sistema no confirmó el registro HID tras ${REGISTER_WATCHDOG_MS / 1000} s. " +
                    "Apaga y enciende el Bluetooth del teléfono y pulsa \"Reiniciar puente\"."
            )
        }
    }

    // ---------------------------------------------------------------- ciclo de vida

    override fun onCreate() {
        super.onCreate()
        instance = this
        startInForeground()
        log("Servicio iniciado (Android ${Build.VERSION.RELEASE}, API ${Build.VERSION.SDK_INT}, ${Build.MANUFACTURER} ${Build.MODEL})")

        // Las difusiones de Bluetooth las envía el proceso com.android.bluetooth,
        // que NO es el UID "system": un receiver RECEIVER_NOT_EXPORTED no las
        // recibe. Son difusiones protegidas (ninguna app puede falsificarlas),
        // así que registrarlo como exportado es seguro.
        ContextCompat.registerReceiver(
            this, btReceiver,
            IntentFilter().apply {
                addAction(BluetoothDevice.ACTION_BOND_STATE_CHANGED)
                addAction(BluetoothAdapter.ACTION_SCAN_MODE_CHANGED)
                addAction(BluetoothAdapter.ACTION_STATE_CHANGED)
            },
            ContextCompat.RECEIVER_EXPORTED
        )

        val adapter = bluetoothManager?.adapter
        if (adapter == null) {
            setStatus("Este teléfono no tiene adaptador Bluetooth.")
            return
        }
        if (!adapter.isEnabled) {
            setStatus("Bluetooth está apagado. Enciéndelo y pulsa \"Reiniciar puente\".")
            return
        }
        log("Adaptador: ${safe { adapter.name }} · modo de escaneo: ${scanModeText(safeScanMode(adapter))}")
        setStatus("Pidiendo el perfil HID Device al sistema...")
        val requested = adapter.getProfileProxy(this, serviceListener, BluetoothProfile.HID_DEVICE)
        log("getProfileProxy(HID_DEVICE) -> $requested")
        if (!requested) setStatus("Este teléfono no expone el perfil HID Device.")
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int = START_NOT_STICKY

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        mainHandler.removeCallbacksAndMessages(null)
        try {
            unregisterReceiver(btReceiver)
        } catch (e: IllegalArgumentException) {
            Log.w(TAG, "Receiver no registrado", e)
        }
        // Anular el registro ANTES de cerrar el proxy: si solo se cierra el proxy,
        // la app HID puede quedar registrada (el stack solo admite una a la vez) y
        // el rol HID Host del teléfono sigue desactivado.
        hidDevice?.let { proxy ->
            hostDevice?.let { proxy.disconnect(it) }
            log("unregisterApp() -> ${proxy.unregisterApp()}")
            bluetoothManager?.adapter?.closeProfileProxy(BluetoothProfile.HID_DEVICE, proxy)
        }
        hidDevice = null
        registered = false
        hostDevice = null
        instance = null
        setStatus("Puente detenido.")
        super.onDestroy()
    }

    // ---------------------------------------------------------------- API para la Activity

    fun sendReport(report: ByteArray) {
        lastReport = report
        val device = hostDevice ?: return
        hidDevice?.sendReport(device, GamepadReport.REPORT_ID, report)
    }

    fun isRegistered() = registered

    // ---------------------------------------------------------------- Bluetooth

    private val serviceListener = object : BluetoothProfile.ServiceListener {
        override fun onServiceConnected(profile: Int, proxy: BluetoothProfile) {
            if (profile != BluetoothProfile.HID_DEVICE) return
            log("Proxy HID_DEVICE conectado")
            hidDevice = proxy as BluetoothHidDevice
            registerHidApp()
        }

        override fun onServiceDisconnected(profile: Int) {
            if (profile != BluetoothProfile.HID_DEVICE) return
            hidDevice = null
            registered = false
            hostDevice = null
            setStatus("El servicio Bluetooth HID del sistema se desconectó.")
        }
    }

    private fun registerHidApp() {
        val sdp = BluetoothHidDeviceAppSdpSettings(
            "Switch Pro Bridge",
            "Puente de Switch Pro Controller a gamepad",
            "SwitchBridge",
            SDP_SUBCLASS_GAMEPAD,
            GamepadReport.DESCRIPTOR
        )
        val qos = BluetoothHidDeviceAppQosSettings(
            BluetoothHidDeviceAppQosSettings.SERVICE_BEST_EFFORT,
            800, 9, 0, 11250, 11250
        )
        val accepted = try {
            hidDevice?.registerApp(sdp, null, qos, mainExecutor, hidCallback) ?: false
        } catch (e: SecurityException) {
            log("registerApp() lanzó SecurityException: ${e.message}")
            false
        }
        log("registerApp(subclass=0x%02X, descriptor=%d bytes) -> %s".format(
            SDP_SUBCLASS_GAMEPAD, GamepadReport.DESCRIPTOR.size, accepted
        ))
        if (accepted) {
            setStatus("Registrando perfil HID (esperando confirmación del sistema)...")
            mainHandler.postDelayed(registerWatchdog, REGISTER_WATCHDOG_MS)
        } else {
            // AOSP devuelve false si otra app (o una ejecución anterior) tiene el
            // perfil, o si la app no estaba en primer plano en ese momento.
            setStatus(
                "Android rechazó el registro HID (otra app lo tiene ocupado o la app " +
                    "no estaba en primer plano). Apaga y enciende el Bluetooth y pulsa " +
                    "\"Reiniciar puente\"."
            )
        }
    }

    private val hidCallback = object : BluetoothHidDevice.Callback() {
        override fun onAppStatusChanged(pluggedDevice: BluetoothDevice?, registered: Boolean) {
            this@HidBridgeService.registered = registered
            mainHandler.removeCallbacks(registerWatchdog)
            log("onAppStatusChanged(registered=$registered, plugged=${pluggedDevice?.describe()})")
            if (!registered) {
                hostDevice = null
                setStatus("Perfil HID NO registrado (el sistema lo liberó).")
                return
            }
            // Solo reconectamos solos con un host "conocido" que no sea otro mando:
            // si el dispositivo guardado es p. ej. el Switch Pro Controller, el
            // intento saliente ocuparía el único canal HID mientras la TV intenta entrar.
            if (pluggedDevice != null && !pluggedDevice.isPeripheral()) {
                setStatus("Registrado. Reconectando con ${pluggedDevice.label()}...")
                log("connect(${pluggedDevice.label()}) -> ${hidDevice?.connect(pluggedDevice)}")
            } else {
                setStatus(
                    "Perfil HID registrado. Pulsa \"Hacer visible\" y empareja desde la TV " +
                        "sin salir de esta app."
                )
            }
        }

        override fun onConnectionStateChanged(device: BluetoothDevice?, state: Int) {
            log("onConnectionStateChanged(${device?.describe()}, ${connStateText(state)})")
            when (state) {
                BluetoothProfile.STATE_CONNECTED -> {
                    hostDevice = device
                    setStatus("Conectado a: ${device?.label()}")
                    device?.let { hidDevice?.sendReport(it, GamepadReport.REPORT_ID, lastReport) }
                }
                BluetoothProfile.STATE_CONNECTING -> setStatus("Conectando con ${device?.label()}...")
                BluetoothProfile.STATE_DISCONNECTED -> {
                    if (device == null || device == hostDevice) hostDevice = null
                    setStatus("Desconectado. Esperando conexión de la TV...")
                }
            }
        }

        override fun onGetReport(device: BluetoothDevice?, type: Byte, id: Byte, bufferSize: Int) {
            log("GET_REPORT(type=$type, id=$id, size=$bufferSize)")
            if (type == BluetoothHidDevice.REPORT_TYPE_INPUT &&
                (id.toInt() == GamepadReport.REPORT_ID || id.toInt() == 0)
            ) {
                hidDevice?.replyReport(device, type, GamepadReport.REPORT_ID.toByte(), lastReport)
            } else {
                hidDevice?.reportError(device, BluetoothHidDevice.ERROR_RSP_INVALID_RPT_ID)
            }
        }

        override fun onSetReport(device: BluetoothDevice?, type: Byte, id: Byte, data: ByteArray?) {
            // El stack no responde por sí mismo a SET_REPORT: hay que mandar el
            // handshake o el host se queda esperando.
            log("SET_REPORT(type=$type, id=$id, ${data?.size ?: 0} bytes)")
            hidDevice?.reportError(device, BluetoothHidDevice.ERROR_RSP_SUCCESS)
        }

        override fun onSetProtocol(device: BluetoothDevice?, protocol: Byte) {
            log("SET_PROTOCOL($protocol)")
        }

        override fun onVirtualCableUnplug(device: BluetoothDevice?) {
            hostDevice = null
            setStatus("La TV eliminó el emparejamiento (virtual cable unplug).")
        }
    }

    private val btReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            when (intent.action) {
                BluetoothAdapter.ACTION_SCAN_MODE_CHANGED -> {
                    val mode = intent.getIntExtra(BluetoothAdapter.EXTRA_SCAN_MODE, -1)
                    log("Modo de escaneo: ${scanModeText(mode)}")
                }
                BluetoothAdapter.ACTION_STATE_CHANGED -> {
                    val state = intent.getIntExtra(BluetoothAdapter.EXTRA_STATE, -1)
                    if (state == BluetoothAdapter.STATE_OFF) {
                        registered = false
                        hostDevice = null
                        setStatus("Bluetooth apagado. Enciéndelo y pulsa \"Reiniciar puente\".")
                    }
                }
                BluetoothDevice.ACTION_BOND_STATE_CHANGED -> onBondStateChanged(intent)
            }
        }
    }

    /**
     * Algunos hosts terminan el emparejamiento pero no abren los canales HID
     * (L2CAP 0x11/0x13) por su cuenta. Si tras el bonding nadie se conecta,
     * iniciamos nosotros la conexión HID hacia ese dispositivo.
     */
    private fun onBondStateChanged(intent: Intent) {
        val device = IntentCompat.getParcelableExtra(
            intent, BluetoothDevice.EXTRA_DEVICE, BluetoothDevice::class.java
        ) ?: return
        val state = intent.getIntExtra(BluetoothDevice.EXTRA_BOND_STATE, BluetoothDevice.ERROR)
        val previous = intent.getIntExtra(BluetoothDevice.EXTRA_PREVIOUS_BOND_STATE, BluetoothDevice.ERROR)
        log("Bond ${device.describe()}: ${bondText(previous)} -> ${bondText(state)}")
        when (state) {
            BluetoothDevice.BOND_BONDING -> setStatus("Emparejando con ${device.label()}...")
            BluetoothDevice.BOND_BONDED -> {
                setStatus("Emparejado con ${device.label()}. Esperando canal HID...")
                mainHandler.postDelayed({
                    if (registered && hostDevice == null && !device.isPeripheral()) {
                        log("El host no abrió el canal HID; connect() -> ${hidDevice?.connect(device)}")
                    }
                }, CONNECT_FALLBACK_DELAY_MS)
            }
            BluetoothDevice.BOND_NONE -> if (previous == BluetoothDevice.BOND_BONDING) {
                setStatus("El emparejamiento con ${device.label()} falló.")
            }
        }
    }

    // ---------------------------------------------------------------- utilidades

    private inline fun <T> safe(block: () -> T): T? = try {
        block()
    } catch (e: SecurityException) {
        null
    }

    /** getScanMode() exige BLUETOOTH_SCAN en Android 12+; si no está, devolvemos -1. */
    private fun safeScanMode(adapter: BluetoothAdapter): Int = safe { adapter.scanMode } ?: -1

    private fun BluetoothDevice.label(): String = safe { name } ?: address

    private fun BluetoothDevice.isPeripheral(): Boolean =
        safe { bluetoothClass?.majorDeviceClass } == BluetoothClass.Device.Major.PERIPHERAL

    private fun BluetoothDevice.describe(): String {
        val cls = safe { bluetoothClass?.deviceClass }
        return "${label()} [${address}${if (cls != null) ", CoD 0x%04X".format(cls) else ""}]"
    }

    private fun scanModeText(mode: Int) = when (mode) {
        BluetoothAdapter.SCAN_MODE_CONNECTABLE_DISCOVERABLE -> "VISIBLE y conectable"
        BluetoothAdapter.SCAN_MODE_CONNECTABLE -> "conectable, NO visible"
        BluetoothAdapter.SCAN_MODE_NONE -> "ni visible ni conectable"
        else -> "desconocido (falta permiso BLUETOOTH_SCAN?)"
    }

    private fun bondText(state: Int) = when (state) {
        BluetoothDevice.BOND_NONE -> "NONE"
        BluetoothDevice.BOND_BONDING -> "BONDING"
        BluetoothDevice.BOND_BONDED -> "BONDED"
        else -> "?"
    }

    private fun connStateText(state: Int) = when (state) {
        BluetoothProfile.STATE_DISCONNECTED -> "DISCONNECTED"
        BluetoothProfile.STATE_CONNECTING -> "CONNECTING"
        BluetoothProfile.STATE_CONNECTED -> "CONNECTED"
        BluetoothProfile.STATE_DISCONNECTING -> "DISCONNECTING"
        else -> "?"
    }

    private fun log(line: String) {
        appendLog(line)
        mainHandler.post { uiListener?.invoke() }
    }

    private fun setStatus(text: String) {
        lastStatus = text
        log("ESTADO: $text")
        if (instance != null) {
            getSystemService(NotificationManager::class.java)
                ?.notify(NOTIFICATION_ID, buildNotification(text))
        }
    }

    private fun startInForeground() {
        getSystemService(NotificationManager::class.java)?.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "Puente HID", NotificationManager.IMPORTANCE_LOW)
        )
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q)
            ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE else 0
        ServiceCompat.startForeground(this, NOTIFICATION_ID, buildNotification(lastStatus), type)
    }

    private fun buildNotification(text: String): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
            .setContentTitle("Switch to Xbox Bridge")
            .setContentText(text)
            .setContentIntent(open)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .build()
    }
}
