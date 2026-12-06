package io.github.xboxbridge.companion;

import android.app.Activity;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.Process;
import android.os.StrictMode;
import android.os.SystemClock;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.os.VibratorManager;
import android.text.InputType;
import android.util.SparseArray;
import android.view.Gravity;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.Switch;
import android.widget.TextView;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;

/**
 * App acompanante de Xbox Bridge: lee el mando conectado al telefono (Razer Kishi u otro)
 * y lo envia por WiFi (UDP) a la laptop, que lo traduce a un mando Xbox Bluetooth para la TV.
 * Tambien: mapeo de botones, latencia en vivo y vibracion del telefono.
 */
public class MainActivity extends Activity implements Net.Listener {

    // Orden de bits de botones del paquete: igual que APP_BUTTONS en linux/xbox_bridge/common.py
    static final String[] BUTTON_BITS = {"BTN_SOUTH", "BTN_EAST", "BTN_NORTH", "BTN_WEST", "BTN_TL",
            "BTN_TR", "BTN_TL2", "BTN_TR2", "BTN_SELECT", "BTN_START", "BTN_MODE", "BTN_THUMBL",
            "BTN_THUMBR", "BTN_C", "BTN_Z"};

    static final SparseArray<String> KEYS = new SparseArray<>();
    static {
        KEYS.put(KeyEvent.KEYCODE_BUTTON_A, "BTN_SOUTH");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_B, "BTN_EAST");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_X, "BTN_NORTH");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_Y, "BTN_WEST");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_L1, "BTN_TL");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_R1, "BTN_TR");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_L2, "BTN_TL2");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_R2, "BTN_TR2");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_SELECT, "BTN_SELECT");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_START, "BTN_START");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_MODE, "BTN_MODE");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_THUMBL, "BTN_THUMBL");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_THUMBR, "BTN_THUMBR");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_C, "BTN_C");
        KEYS.put(KeyEvent.KEYCODE_BUTTON_Z, "BTN_Z");
    }

    // Filas de la pantalla de mapeo (igual que XBOX_HID_BUTTONS en common.py, sin Captura)
    static final String[][] MAP_ROWS = {
            {"BTN_SOUTH", "A  (abajo)"}, {"BTN_EAST", "B  (derecha)"}, {"BTN_NORTH", "X  (izquierda)"},
            {"BTN_WEST", "Y  (arriba)"}, {"BTN_TL", "LB"}, {"BTN_TR", "RB"}, {"BTN_SELECT", "View ⧉"},
            {"BTN_START", "Menú ☰"}, {"BTN_MODE", "Xbox (View + Menú)"},
            {"BTN_THUMBL", "Clic stick izq. (y extra izq.)"}, {"BTN_THUMBR", "Clic stick der. (y extra der.)"},
            {"BTN_C", "Botón extra 1"}, {"BTN_Z", "Botón extra 2"}};
    static final String[][] TARGETS = {
            {"A", "A"}, {"B", "B"}, {"X", "X"}, {"Y", "Y"}, {"LB", "LB"}, {"RB", "RB"},
            {"LT", "LT (gatillo)"}, {"RT", "RT (gatillo)"}, {"VIEW", "View ⧉"}, {"MENU", "Menú ☰"},
            {"XBOX", "Botón Xbox"}, {"SHARE", "Compartir"}, {"LS", "Clic stick izq."},
            {"RS", "Clic stick der."}, {"NONE", "— Nada —"}};

    private final Handler ui = new Handler(Looper.getMainLooper());
    private Net net;
    private SharedPreferences prefs;
    private WifiManager.WifiLock wifiLock;
    private Vibrator vibrator;

    // Estado del mando
    private int buttons, lx, ly, rx, ry, lt, rt, hx, hy;
    private int dpadKeys;            // cruceta enviada como teclas (bits: arriba,abajo,izq,der)
    private long lastEventTime;
    private long lastSend;
    private String padName;
    private boolean comboXbox;

    // Vistas
    private TextView statusTv, latencyTv, padTv, inputTv, pairInfo, pairedTv;
    private EditText ipEdit, codeEdit;
    private LinearLayout pairBox, mainBox, mapBox;
    private Button useAppBtn;
    private Switch rumbleSw;
    private final LinkedHashMap<String, Spinner> mapSpinners = new LinkedHashMap<>();
    private boolean updatingUi;
    private boolean dimmed;
    private JSONObject lastStatus;
    private long lastStatusTime;

    // ------------------------------------------------------------------ ciclo de vida
    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        // Los paquetes se envian desde el hilo principal (UDP, sin bloqueo): asi no hay saltos
        // entre hilos que anadan retraso.
        StrictMode.setThreadPolicy(StrictMode.ThreadPolicy.LAX);
        prefs = getSharedPreferences("bridge", MODE_PRIVATE);
        comboXbox = prefs.getBoolean("combo_xbox", true);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        vibrator = ((VibratorManager) getSystemService(Context.VIBRATOR_MANAGER_SERVICE)).getDefaultVibrator();
        buildUi();
        try {
            net = new Net(this);
        } catch (Exception e) {
            statusTv.setText("No se pudo abrir la red: " + e.getMessage());
            return;
        }
        net.setLaptop(prefs.getString("ip", null));
        net.setToken(prefs.getString("token", null));
        refreshPairUi();
        if (!net.ready()) net.discover(null);
    }

    @Override
    protected void onResume() {
        super.onResume();
        Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_DISPLAY);
        WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        if (wifiLock == null) {
            // Modo WiFi de baja latencia: sin ahorro de energia mientras la app esta en pantalla
            wifiLock = wm.createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "xbox-bridge");
            wifiLock.setReferenceCounted(false);
        }
        wifiLock.acquire();
        ui.post(tick);
        ui.post(pingTick);
    }

    @Override
    protected void onPause() {
        super.onPause();
        ui.removeCallbacks(tick);
        ui.removeCallbacks(pingTick);
        if (wifiLock != null) wifiLock.release();
        // Soltar todo para que no quede un boton "pegado" en la TV
        buttons = lx = ly = rx = ry = lt = rt = hx = hy = dpadKeys = 0;
        if (net != null) net.sendInput(true, SystemClock.uptimeMillis(), 0, 0, 0, 0, 0, 0, 0, 0, 0);
        if (vibrator != null) vibrator.cancel();
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        if (net != null) net.close();
    }

    // Latido: mantiene viva la conexion aunque el mando este quieto (25 por segundo)
    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            long now = SystemClock.uptimeMillis();
            if (now - lastSend >= 35) sendState(false, now);
            ui.postDelayed(this, 40);
        }
    };

    private int pingCount;
    private final Runnable pingTick = new Runnable() {
        @Override
        public void run() {
            if (net != null) {
                net.ping();
                if (pingCount++ % 4 == 0) sendJson(null);
                if (!net.ready() && pingCount % 8 == 0) net.discover(null);
                refreshStatusUi();
            }
            ui.postDelayed(this, 250);
        }
    };

    // ------------------------------------------------------------------ mando
    private static boolean isPad(android.view.InputEvent ev) {
        InputDevice d = ev.getDevice();
        if (d == null || d.isVirtual()) return false;
        int s = ev.getSource();
        return (s & InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD
                || (s & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK
                || ((s & InputDevice.SOURCE_DPAD) == InputDevice.SOURCE_DPAD && d.isExternal());
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent e) {
        InputDevice d = e.getDevice();
        boolean external = d != null && !d.isVirtual() && d.isExternal();
        if (!isPad(e)) {
            // Botones de sistema del mando (p. ej. Captura del Kishi = bajar volumen): ignorarlos
            if (external && (e.getKeyCode() == KeyEvent.KEYCODE_VOLUME_DOWN
                    || e.getKeyCode() == KeyEvent.KEYCODE_VOLUME_UP)) return true;
            return super.dispatchKeyEvent(e);
        }
        if (d != null) padName = d.getName();
        int code = e.getKeyCode();
        boolean down = e.getAction() == KeyEvent.ACTION_DOWN;
        if (e.getAction() == KeyEvent.ACTION_MULTIPLE) return true;
        int dbit = code == KeyEvent.KEYCODE_DPAD_UP ? 1 : code == KeyEvent.KEYCODE_DPAD_DOWN ? 2
                : code == KeyEvent.KEYCODE_DPAD_LEFT ? 4 : code == KeyEvent.KEYCODE_DPAD_RIGHT ? 8 : 0;
        if (dbit != 0) {
            dpadKeys = down ? dpadKeys | dbit : dpadKeys & ~dbit;
            hy = (dpadKeys & 1) != 0 ? -1 : (dpadKeys & 2) != 0 ? 1 : 0;
            hx = (dpadKeys & 4) != 0 ? -1 : (dpadKeys & 8) != 0 ? 1 : 0;
        } else {
            String name = KEYS.get(code);
            if (name == null) {
                if (code == KeyEvent.KEYCODE_BACK) return true;   // nunca salir de la app con el mando
                return super.dispatchKeyEvent(e);
            }
            int bit = 1 << indexOf(name);
            buttons = down ? buttons | bit : buttons & ~bit;
        }
        if (e.getRepeatCount() == 0) {
            noteDelay(e.getEventTime() * 1_000_000L);
            sendState(true, e.getEventTime());
        }
        return true;
    }

    @Override
    public boolean dispatchGenericMotionEvent(MotionEvent e) {
        int s = e.getSource();
        if ((s & InputDevice.SOURCE_JOYSTICK) != InputDevice.SOURCE_JOYSTICK
                || e.getAction() != MotionEvent.ACTION_MOVE)
            return super.dispatchGenericMotionEvent(e);
        InputDevice d = e.getDevice();
        if (d != null) padName = d.getName();
        lx = stick(e, MotionEvent.AXIS_X);
        ly = stick(e, MotionEvent.AXIS_Y);
        rx = stick(e, MotionEvent.AXIS_Z);
        ry = stick(e, MotionEvent.AXIS_RZ);
        lt = trigger(e, MotionEvent.AXIS_BRAKE, MotionEvent.AXIS_LTRIGGER);
        rt = trigger(e, MotionEvent.AXIS_GAS, MotionEvent.AXIS_RTRIGGER);
        if (d != null && d.getMotionRange(MotionEvent.AXIS_HAT_X, s) != null) {
            hx = Math.round(e.getAxisValue(MotionEvent.AXIS_HAT_X));
            hy = Math.round(e.getAxisValue(MotionEvent.AXIS_HAT_Y));
        }
        noteDelay(e.getEventTimeNanos());
        sendState(true, e.getEventTime());
        return true;
    }

    private static int stick(MotionEvent e, int axis) {
        float v = e.getAxisValue(axis);
        InputDevice.MotionRange r = e.getDevice() == null ? null : e.getDevice().getMotionRange(axis, e.getSource());
        if (r != null && Math.abs(v) <= r.getFlat()) v = 0;
        return Math.max(-32767, Math.min(32767, Math.round(v * 32767)));
    }

    private static int trigger(MotionEvent e, int a, int b) {
        float v = Math.max(e.getAxisValue(a), e.getAxisValue(b));
        return Math.max(0, Math.min(1023, Math.round(v * 1023)));
    }

    private static int indexOf(String name) {
        for (int i = 0; i < BUTTON_BITS.length; i++) if (BUTTON_BITS[i].equals(name)) return i;
        return 31;
    }

    // Retraso de Android: desde que el kernel recibio el evento del mando hasta nuestra app
    private final java.util.ArrayDeque<Double> delays = new java.util.ArrayDeque<>();

    private void noteDelay(long eventNanos) {
        double ms = (SystemClock.uptimeNanos() - eventNanos) / 1e6;
        if (ms < 0 || ms > 500) return;
        delays.addLast(ms);
        while (delays.size() > 100) delays.removeFirst();
    }

    private double[] delayStats() {
        if (delays.size() < 5) return null;
        ArrayList<Double> v = new ArrayList<>(delays);
        java.util.Collections.sort(v);
        return new double[]{v.get(v.size() / 2), v.get(Math.max(0, (int) (v.size() * 0.95) - 1))};
    }

    private void sendState(boolean changed, long eventTime) {
        if (net == null) return;
        lastSend = SystemClock.uptimeMillis();
        if (changed) lastEventTime = eventTime;
        int out = buttons;
        // El boton Razer del Kishi no llega a Android: View + Menu juntos = boton Xbox
        int combo = (1 << indexOf("BTN_SELECT")) | (1 << indexOf("BTN_START"));
        if (comboXbox && (out & combo) == combo) out = (out & ~combo) | (1 << indexOf("BTN_MODE"));
        net.sendInput(changed, changed ? eventTime : lastEventTime,
                out, lx, ly, rx, ry, lt, rt, hx, hy);
        if (changed) updateInputUi();
    }

    // ------------------------------------------------------------------ red -> app
    @Override
    public void onHello(final String ip, final String name) {
        ui.post(() -> {
            if (prefs.getString("token", null) != null) return;
            if (ipEdit.getText().length() == 0 || !net.ready()) {
                ipEdit.setText(ip);
                pairInfo.setText("Laptop encontrada: " + name + " (" + ip + "). Escribe el código "
                        + "que muestra la app de la laptop (pestaña Control).");
            }
        });
    }

    @Override
    public void onPairResult(final boolean ok, final String tokenOrError, final String name) {
        ui.post(() -> {
            if (!ok) {
                pairInfo.setText("✗ " + tokenOrError);
                return;
            }
            InetAddressHolder.save(prefs, ipEdit.getText().toString().trim(), tokenOrError, name);
            net.setToken(tokenOrError);
            ((android.view.inputmethod.InputMethodManager) getSystemService(INPUT_METHOD_SERVICE))
                    .hideSoftInputFromWindow(codeEdit.getWindowToken(), 0);
            getWindow().getDecorView().findFocus();
            codeEdit.clearFocus();
            ipEdit.clearFocus();
            refreshPairUi();
            sendJson(null);
        });
    }

    @Override
    public void onStatus(final JSONObject st) {
        ui.post(() -> {
            lastStatus = st;
            lastStatusTime = SystemClock.uptimeMillis();
            applyStatus(st);
        });
    }

    @Override
    public void onRumble(int strong, int weak, int ms) {
        int amp = Math.min(255, Math.round(Math.max(strong, weak * 0.7f) * 2.55f));
        if (amp <= 0 || ms <= 0) {
            vibrator.cancel();
        } else {
            vibrator.vibrate(VibrationEffect.createOneShot(Math.min(ms, 5000), amp),
                    android.os.VibrationAttributes.createForUsage(android.os.VibrationAttributes.USAGE_MEDIA));
        }
    }

    @Override
    public void onUnpaired() {
        ui.post(() -> {
            if (prefs.getString("token", null) == null) return;
            prefs.edit().remove("token").apply();
            net.setToken(null);
            refreshPairUi();
            pairInfo.setText("La laptop olvidó este teléfono. Vuelve a emparejarlo con el código.");
        });
    }

    private void sendJson(String cmd, Object... kv) {
        if (net == null || !net.ready()) return;
        try {
            JSONObject o = new JSONObject();
            if (cmd != null) o.put("cmd", cmd);
            for (int i = 0; i + 1 < kv.length; i += 2) o.put((String) kv[i], kv[i + 1]);
            double[] r = net.rttStats();
            if (r != null) o.put("rtt", round1(r[0])).put("rtt_p95", round1(r[1]));
            double[] d = delayStats();
            if (d != null) o.put("android", round1(d[0])).put("android_p95", round1(d[1]));
            o.put("model", Build.MODEL);
            if (padName != null) o.put("pad", padName);
            net.json(o);
        } catch (Exception ignored) {
        }
    }

    private static double round1(double v) { return Math.round(v * 10) / 10.0; }

    // ------------------------------------------------------------------ interfaz
    private int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }

    private TextView text(String s, int sp, boolean bold) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(Color.rgb(230, 230, 230));
        if (bold) t.setTypeface(Typeface.DEFAULT_BOLD);
        t.setPadding(0, dp(4), 0, dp(4));
        return t;
    }

    private LinearLayout card(LinearLayout parent, String title) {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        c.setPadding(dp(14), dp(10), dp(14), dp(12));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.rgb(36, 38, 42));
        bg.setCornerRadius(dp(12));
        c.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.setMargins(0, dp(6), 0, dp(6));
        parent.addView(c, lp);
        if (title != null) {
            TextView t = text(title, 17, true);
            t.setTextColor(Color.rgb(16, 200, 90));
            c.addView(t);
        }
        return c;
    }

    private Button button(String s, View.OnClickListener l) {
        Button b = new Button(this);
        b.setText(s);
        b.setAllCaps(false);
        b.setOnClickListener(l);
        b.setFocusable(false);   // el mando no debe "pulsar" botones de la app
        return b;
    }

    private void buildUi() {
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(Color.rgb(20, 21, 24));
        scroll.setFocusable(true);
        scroll.setFocusableInTouchMode(true);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(14), dp(36), dp(14), dp(24));
        scroll.addView(root);

        TextView title = text("🎮 Xbox Bridge", 24, true);
        root.addView(title);

        // --- emparejar
        pairBox = card(root, "Conectar con la laptop");
        pairInfo = text("Buscando la laptop en tu WiFi…", 14, false);
        pairBox.addView(pairInfo);
        ipEdit = new EditText(this);
        ipEdit.setHint("IP de la laptop (p. ej. 192.168.0.17)");
        ipEdit.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        ipEdit.setTextColor(Color.WHITE);
        pairBox.addView(ipEdit);
        codeEdit = new EditText(this);
        codeEdit.setHint("Código de 6 dígitos");
        codeEdit.setInputType(InputType.TYPE_CLASS_NUMBER);
        codeEdit.setTextColor(Color.WHITE);
        pairBox.addView(codeEdit);
        LinearLayout prow = new LinearLayout(this);
        prow.addView(button("🔍 Buscar", v -> {
            pairInfo.setText("Buscando la laptop en tu WiFi…");
            net.discover(ipEdit.getText().toString().trim());
        }), new LinearLayout.LayoutParams(0, -2, 1));
        prow.addView(button("🔗 Emparejar", v -> {
            String ip = ipEdit.getText().toString().trim();
            if (ip.isEmpty()) { pairInfo.setText("Falta la IP de la laptop."); return; }
            net.setLaptop(ip);
            pairInfo.setText("Emparejando…");
            net.pair(codeEdit.getText().toString().trim(), Build.MANUFACTURER + " " + Build.MODEL);
        }), new LinearLayout.LayoutParams(0, -2, 1));
        pairBox.addView(prow);

        // --- principal
        mainBox = new LinearLayout(this);
        mainBox.setOrientation(LinearLayout.VERTICAL);
        root.addView(mainBox);

        LinearLayout st = card(mainBox, "Estado");
        statusTv = text("…", 15, false);
        st.addView(statusTv);
        padTv = text("Mando: pulsa cualquier botón", 15, false);
        st.addView(padTv);
        inputTv = text("", 13, false);
        inputTv.setTypeface(Typeface.MONOSPACE);
        inputTv.setTextColor(Color.rgb(170, 170, 170));
        st.addView(inputTv);
        useAppBtn = button("Usar este teléfono como mando", v -> sendJson("use_app"));
        st.addView(useAppBtn);

        LinearLayout lat = card(mainBox, "Latencia");
        latencyTv = text("Midiendo…", 15, false);
        latencyTv.setTypeface(Typeface.MONOSPACE);
        lat.addView(latencyTv);

        LinearLayout rb = card(mainBox, "Vibración");
        rumbleSw = new Switch(this);
        rumbleSw.setText("Vibrar el teléfono con el juego");
        rumbleSw.setTextColor(Color.rgb(230, 230, 230));
        rumbleSw.setFocusable(false);
        rumbleSw.setOnCheckedChangeListener((w, on) -> {
            if (!updatingUi) sendJson("set_rumble", "on", on);
        });
        rb.addView(rumbleSw);
        rb.addView(button("Probar vibración", v -> sendJson("test_rumble")));
        rb.addView(text("El Kishi no tiene motor: vibra el teléfono que va en el mando.", 13, false));

        mapBox = card(mainBox, "Botones → mando Xbox");
        mapBox.addView(text("Pulsa un botón del mando: su fila se ilumina. Los cambios se guardan "
                + "en la laptop al momento.", 13, false));
        Switch combo = new Switch(this);
        combo.setText("View ⧉ + Menú ☰ juntos = botón Xbox (el botón Razer no llega a Android)");
        combo.setTextColor(Color.rgb(230, 230, 230));
        combo.setFocusable(false);
        combo.setChecked(comboXbox);
        combo.setOnCheckedChangeListener((w, on) -> {
            comboXbox = on;
            prefs.edit().putBoolean("combo_xbox", on).apply();
        });
        mapBox.addView(combo);
        mapBox.addView(text("Los botones extra del Kishi envían lo mismo que los clics de los sticks "
                + "(viene así del mando). Para cambiarlos usa la app Razer Nexus.", 12, false));
        ArrayList<String> labels = new ArrayList<>();
        for (String[] t : TARGETS) labels.add(t[1]);
        for (String[] row : MAP_ROWS) {
            LinearLayout r = new LinearLayout(this);
            r.setGravity(Gravity.CENTER_VERTICAL);
            TextView l = text(row[1], 15, false);
            r.addView(l, new LinearLayout.LayoutParams(0, -2, 1));
            Spinner sp = new Spinner(this);
            ArrayAdapter<String> ad = new ArrayAdapter<>(this, android.R.layout.simple_spinner_item, labels);
            ad.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
            sp.setAdapter(ad);
            sp.setFocusable(false);
            sp.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
                public void onItemSelected(AdapterView<?> p, View v, int pos, long id) { onMapChanged(); }
                public void onNothingSelected(AdapterView<?> p) {}
            });
            r.addView(sp, new LinearLayout.LayoutParams(0, -2, 1));
            r.setTag(l);
            mapBox.addView(r);
            mapSpinners.put(row[0], sp);
        }
        mapBox.addView(button("Restablecer (cada botón a su igual de Xbox)", v -> {
            JSONObject m = new JSONObject();
            String[][] def = {{"BTN_SOUTH", "A"}, {"BTN_EAST", "B"}, {"BTN_NORTH", "X"}, {"BTN_WEST", "Y"},
                    {"BTN_TL", "LB"}, {"BTN_TR", "RB"}, {"BTN_SELECT", "VIEW"}, {"BTN_START", "MENU"},
                    {"BTN_MODE", "XBOX"}, {"BTN_THUMBL", "LS"}, {"BTN_THUMBR", "RS"}, {"BTN_C", "NONE"},
                    {"BTN_Z", "NONE"}, {"BTN_TL2", "NONE"}, {"BTN_TR2", "NONE"}, {"KEY_POWER", "NONE"}};
            try {
                for (String[] d : def) m.put(d[0], d[1]);
            } catch (Exception ignored) {
            }
            sendJson("set_mapping", "mapping", m);
        }));

        LinearLayout more = card(mainBox, "Más");
        more.addView(button("🌙 Atenuar pantalla (ahorra batería)", v -> toggleDim()));
        pairedTv = text("", 13, false);
        more.addView(pairedTv);
        more.addView(button("Olvidar esta laptop", v -> {
            prefs.edit().remove("token").apply();
            net.setToken(null);
            refreshPairUi();
            net.discover(null);
        }));
        more.addView(text("La app debe quedar abierta en pantalla mientras juegas (Android no deja "
                + "leer el mando con la app en segundo plano). No pulses el botón de Captura del "
                + "Kishi: apaga la pantalla.", 12, false));

        setContentView(scroll);
        scroll.requestFocus();
        // Recibir los movimientos de los sticks al instante (sin agrupar por fotograma)
        scroll.requestUnbufferedDispatch(InputDevice.SOURCE_CLASS_JOYSTICK);
    }

    private void toggleDim() {
        dimmed = !dimmed;
        WindowManager.LayoutParams lp = getWindow().getAttributes();
        lp.screenBrightness = dimmed ? 0.01f : WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE;
        getWindow().setAttributes(lp);
    }

    private void refreshPairUi() {
        boolean paired = prefs.getString("token", null) != null;
        pairBox.setVisibility(paired ? View.GONE : View.VISIBLE);
        mainBox.setVisibility(paired ? View.VISIBLE : View.GONE);
        if (paired) {
            pairedTv.setText("Laptop: " + prefs.getString("name", "?") + " (" + prefs.getString("ip", "?") + ")");
        } else {
            String ip = prefs.getString("ip", "");
            if (ipEdit.getText().length() == 0) ipEdit.setText(ip);
        }
    }

    private void onMapChanged() {
        if (updatingUi) return;
        JSONObject m = new JSONObject();
        try {
            if (lastStatus != null && lastStatus.optJSONObject("mapping") != null) {
                JSONObject old = lastStatus.getJSONObject("mapping");
                for (Iterator<String> it = old.keys(); it.hasNext(); ) {
                    String k = it.next();
                    m.put(k, old.get(k));
                }
            }
            for (Map.Entry<String, Spinner> en : mapSpinners.entrySet())
                m.put(en.getKey(), TARGETS[en.getValue().getSelectedItemPosition()][0]);
        } catch (Exception ignored) {
        }
        sendJson("set_mapping", "mapping", m);
    }

    private void applyStatus(JSONObject st) {
        updatingUi = true;
        try {
            JSONObject m = st.optJSONObject("mapping");
            if (m != null) {
                for (Map.Entry<String, Spinner> en : mapSpinners.entrySet()) {
                    String want = m.optString(en.getKey(), "NONE");
                    for (int i = 0; i < TARGETS.length; i++) {
                        if (TARGETS[i][0].equals(want) && en.getValue().getSelectedItemPosition() != i)
                            en.getValue().setSelection(i, false);
                    }
                }
            }
            if (rumbleSw.isChecked() != st.optBoolean("rumble", true))
                rumbleSw.setChecked(st.optBoolean("rumble", true));
        } finally {
            updatingUi = false;
        }
        useAppBtn.setVisibility("app".equals(st.optString("source")) ? View.GONE : View.VISIBLE);
        refreshStatusUi();
    }

    private void refreshStatusUi() {
        if (net == null || !net.ready() || statusTv == null) return;
        boolean alive = (System.nanoTime() - net.lastReply) < 2_000_000_000L;
        JSONObject st = lastStatus;
        StringBuilder s = new StringBuilder();
        if (!alive) {
            s.append("✗ Sin respuesta de la laptop (").append(prefs.getString("ip", "?"))
                    .append("). ¿Está encendida y en la misma WiFi?");
        } else {
            s.append("✓ Conectado a ").append(prefs.getString("name", "laptop")).append(" por WiFi\n");
            if (st != null) {
                String tv = st.optString("tv");
                s.append("TV: ").append("connected".equals(tv) ? "✓ conectada (" + st.optString("tv_name", "") + ")"
                        : "waiting".equals(tv) ? "esperando… (pulsa el botón Razer para reconectar)"
                        : "modo mando apagado en la laptop");
                if (!"app".equals(st.optString("source")))
                    s.append("\n⚠ La laptop está usando otra fuente: pulsa «Usar este teléfono como mando».");
            }
        }
        statusTv.setText(s.toString());
        padTv.setText(padName == null ? "Mando: pulsa cualquier botón del mando" : "Mando: " + padName);

        double[] r = net.rttStats();
        StringBuilder l = new StringBuilder();
        if (r != null)
            l.append(String.format(Locale.US, "WiFi (ida):   %5.1f ms  picos %.0f\n", r[0] / 2, r[1] / 2));
        double[] dl = delayStats();
        if (dl != null)
            l.append(String.format(Locale.US, "Android:      %5.1f ms  picos %.0f\n", dl[0], dl[1]));
        if (st != null && alive) {
            JSONObject lat = st.optJSONObject("latency");
            if (lat != null) {
                if (lat.has("bridge_avg"))
                    l.append(String.format(Locale.US, "Laptop:       %5.1f ms\n", lat.optDouble("bridge_avg")));
                if (lat.has("bt_rtt"))
                    l.append(String.format(Locale.US, "Bluetooth TV: %5.1f ms\n", lat.optDouble("bt_rtt") / 2));
                if (lat.has("total"))
                    l.append(String.format(Locale.US, "TOTAL aprox.: %5.1f ms", lat.optDouble("total")));
                else
                    l.append("TOTAL: mueve el mando para medir");
            }
        }
        latencyTv.setText(l.length() == 0 ? "Midiendo…" : l.toString());
    }

    private void updateInputUi() {
        StringBuilder s = new StringBuilder();
        for (int i = 0; i < BUTTON_BITS.length; i++)
            if ((buttons >> i & 1) != 0) s.append(BUTTON_BITS[i].replace("BTN_", "")).append(' ');
        inputTv.setText(String.format(Locale.US, "%sL(%+.2f,%+.2f) R(%+.2f,%+.2f) LT %d RT %d cruceta %d,%d",
                s, lx / 32767f, ly / 32767f, rx / 32767f, ry / 32767f, lt, rt, hx, hy));
        for (Map.Entry<String, Spinner> en : mapSpinners.entrySet()) {
            View row = (View) en.getValue().getParent();
            boolean on = (buttons >> indexOf(en.getKey()) & 1) != 0;
            row.setBackgroundColor(on ? Color.rgb(16, 90, 50) : Color.TRANSPARENT);
        }
    }

    /** Guarda la laptop emparejada. */
    static final class InetAddressHolder {
        static void save(SharedPreferences p, String ip, String token, String name) {
            p.edit().putString("ip", ip).putString("token", token).putString("name", name).apply();
        }
    }
}
