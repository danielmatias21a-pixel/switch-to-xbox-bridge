package com.example.xboxbridge

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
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

/**
 * Servicio en primer plano que mantiene registrado el perfil Bluetooth HID Device.
 *
 * ¿Por qué un servicio y no la Activity? El HidDeviceService de Android
 * (AOSP, packages/modules/Bluetooth) anula automáticamente el registro de la
 * app HID en cuanto su proceso deja de ser "visible" (importance > VISIBLE).
 * Si el usuario sale de la app (por ejemplo, a Ajustes > Bluetooth para que
 * el teléfono sea visible) el perfil desaparece y la TV ya no puede abrir los
 * canales HID: "Unable to connect to device". Un foreground service mantiene
 * al proceso en importance FOREGROUND_SERVICE, que sí está por debajo del corte.
 */
@SuppressLint("MissingPermission") // La Activity solo arranca el servicio con BLUETOOTH_CONNECT concedido.
class HidBridgeService : Service() {

    companion object {
        private const val TAG = "HidBridgeService"
        private const val CHANNEL_ID = "hid_bridge"
        private const val NOTIFICATION_ID = 1
        private const val CONNECT_FALLBACK_DELAY_MS = 2500L

        /** Instancia viva (o null). La Activity la usa para enviar reports. */
        @Volatile
        var instance: HidBridgeService? = null
            private set

        /** Último estado legible para la UI y un listener opcional (se llama en el hilo principal). */
        @Volatile
        var lastStatus: String = "Detenido"
            private set
        var statusListener: ((String) -> Unit)? = null
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val bluetoothManager by lazy { getSystemService(BluetoothManager::class.java) }

    private var hidDevice: BluetoothHidDevice? = null
    private var registered = false
    private var hostDevice: BluetoothDevice? = null
    private var lastReport: ByteArray = GamepadReport().snapshot()

    // ---------------------------------------------------------------- ciclo de vida

    override fun onCreate() {
        super.onCreate()
        instance = this
        startInForeground()
        ContextCompat.registerReceiver(
            this, bondReceiver,
            IntentFilter(BluetoothDevice.ACTION_BOND_STATE_CHANGED),
            ContextCompat.RECEIVER_NOT_EXPORTED
        )
        val adapter = bluetoothManager?.adapter
        if (adapter == null || !adapter.isEnabled) {
            setStatus("Bluetooth está apagado. Enciéndelo y vuelve a abrir la app.")
            return
        }
        setStatus("Registrando perfil Bluetooth HID...")
        if (!adapter.getProfileProxy(this, serviceListener, BluetoothProfile.HID_DEVICE)) {
            setStatus("Este teléfono no expone el perfil HID Device.")
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int = START_NOT_STICKY

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        mainHandler.removeCallbacksAndMessages(null)
        try {
            unregisterReceiver(bondReceiver)
        } catch (e: IllegalArgumentException) {
            Log.w(TAG, "Receiver no registrado", e)
        }
        // FIX: anular el registro ANTES de cerrar el proxy. Si solo se cierra el
        // proxy, la app HID puede quedar registrada (el stack solo admite una a la
        // vez) y el siguiente registerApp() falla; además el rol HID Host del
        // teléfono sigue desactivado, así que otros mandos BT no pueden reconectar.
        hidDevice?.let { proxy ->
            hostDevice?.let { proxy.disconnect(it) }
            // Siempre: el registro puede estar aceptado aunque onAppStatusChanged
            // aún no haya llegado. Si no hay nada registrado, simplemente devuelve false.
            proxy.unregisterApp()
            bluetoothManager?.adapter?.closeProfileProxy(BluetoothProfile.HID_DEVICE, proxy)
        }
        hidDevice = null
        registered = false
        hostDevice = null
        instance = null
        setStatus("Detenido")
        super.onDestroy()
    }

    // ---------------------------------------------------------------- API para la Activity

    fun sendReport(report: ByteArray) {
        lastReport = report
        val device = hostDevice ?: return
        hidDevice?.sendReport(device, GamepadReport.REPORT_ID, report)
    }

    // ---------------------------------------------------------------- Bluetooth

    private val serviceListener = object : BluetoothProfile.ServiceListener {
        override fun onServiceConnected(profile: Int, proxy: BluetoothProfile) {
            if (profile != BluetoothProfile.HID_DEVICE) return
            hidDevice = proxy as BluetoothHidDevice
            registerHidApp()
        }

        override fun onServiceDisconnected(profile: Int) {
            if (profile != BluetoothProfile.HID_DEVICE) return
            hidDevice = null
            registered = false
            hostDevice = null
            setStatus("El servicio Bluetooth HID se desconectó.")
        }
    }

    private fun registerHidApp() {
        val sdp = BluetoothHidDeviceAppSdpSettings(
            "Switch Pro Bridge",
            "Puente de Switch Pro Controller a gamepad",
            "SwitchBridge",
            BluetoothHidDevice.SUBCLASS2_GAMEPAD, // 0x08: Peripheral / Gamepad
            GamepadReport.DESCRIPTOR
        )
        val qos = BluetoothHidDeviceAppQosSettings(
            BluetoothHidDeviceAppQosSettings.SERVICE_BEST_EFFORT,
            800, 9, 0, 11250, 11250
        )
        // registerApp() devuelve false si OTRA app (o una instancia anterior que no
        // llamó a unregisterApp) ya tiene el perfil, o si no estamos en primer plano.
        val accepted = hidDevice?.registerApp(sdp, null, qos, mainExecutor, hidCallback) ?: false
        if (!accepted) {
            setStatus(
                "Android rechazó el registro HID. Probablemente otra app (o una " +
                    "ejecución anterior) lo tiene ocupado: apaga y enciende el Bluetooth " +
                    "y vuelve a abrir la app."
            )
        }
    }

    private val hidCallback = object : BluetoothHidDevice.Callback() {
        override fun onAppStatusChanged(pluggedDevice: BluetoothDevice?, registered: Boolean) {
            this@HidBridgeService.registered = registered
            if (!registered) {
                hostDevice = null
                setStatus("Perfil HID no registrado (Android lo liberó).")
                return
            }
            if (pluggedDevice != null) {
                // Host con "virtual cable" de una sesión anterior: reconectamos nosotros.
                setStatus("Registrado. Reconectando con ${pluggedDevice.label()}...")
                hidDevice?.connect(pluggedDevice)
            } else {
                setStatus(
                    "Listo. Pulsa \"Hacer visible\" y empareja desde la TV " +
                        "(Ajustes > Bluetooth en la TV). No salgas de esta app."
                )
            }
        }

        override fun onConnectionStateChanged(device: BluetoothDevice?, state: Int) {
            when (state) {
                BluetoothProfile.STATE_CONNECTED -> {
                    hostDevice = device
                    mainHandler.removeCallbacksAndMessages(null)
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
            // Solo tenemos un input report (ID 1). Responder con datos a un
            // GET_REPORT de tipo/ID inexistente confunde a algunos hosts y cortan
            // la conexión justo después de emparejar.
            if (type == BluetoothHidDevice.REPORT_TYPE_INPUT &&
                (id.toInt() == GamepadReport.REPORT_ID || id.toInt() == 0)
            ) {
                hidDevice?.replyReport(device, type, GamepadReport.REPORT_ID.toByte(), lastReport)
            } else {
                hidDevice?.reportError(device, BluetoothHidDevice.ERROR_RSP_INVALID_RPT_ID)
            }
        }

        override fun onSetReport(device: BluetoothDevice?, type: Byte, id: Byte, data: ByteArray?) {
            // No tenemos output/feature reports (rumble, LEDs...): lo aceptamos sin más
            // para que el host no se quede esperando el handshake.
            hidDevice?.reportError(device, BluetoothHidDevice.ERROR_RSP_SUCCESS)
        }

        override fun onVirtualCableUnplug(device: BluetoothDevice?) {
            hostDevice = null
            setStatus("La TV eliminó el emparejamiento (virtual cable unplug).")
        }
    }

    /**
     * Algunos hosts terminan el emparejamiento pero no abren los canales HID
     * (L2CAP 0x11/0x13) por su cuenta. Si tras el bonding nadie se conecta,
     * iniciamos nosotros la conexión HID hacia ese dispositivo.
     */
    private val bondReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val device = IntentCompat.getParcelableExtra(
                intent, BluetoothDevice.EXTRA_DEVICE, BluetoothDevice::class.java
            ) ?: return
            when (intent.getIntExtra(BluetoothDevice.EXTRA_BOND_STATE, BluetoothDevice.ERROR)) {
                BluetoothDevice.BOND_BONDING -> setStatus("Emparejando con ${device.label()}...")
                BluetoothDevice.BOND_BONDED -> {
                    setStatus("Emparejado con ${device.label()}. Esperando canal HID...")
                    mainHandler.postDelayed({
                        if (registered && hostDevice == null) {
                            Log.i(TAG, "Host no abrió el canal HID; conectando desde el teléfono")
                            hidDevice?.connect(device)
                        }
                    }, CONNECT_FALLBACK_DELAY_MS)
                }
                BluetoothDevice.BOND_NONE -> {
                    val previous = intent.getIntExtra(
                        BluetoothDevice.EXTRA_PREVIOUS_BOND_STATE, BluetoothDevice.ERROR
                    )
                    if (previous == BluetoothDevice.BOND_BONDING) {
                        setStatus("El emparejamiento con ${device.label()} falló.")
                    }
                }
            }
        }
    }

    // ---------------------------------------------------------------- utilidades

    private fun BluetoothDevice.label(): String = try {
        name ?: address
    } catch (e: SecurityException) {
        address
    }

    private fun setStatus(text: String) {
        Log.i(TAG, text)
        lastStatus = text
        mainHandler.post { statusListener?.invoke(text) }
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
