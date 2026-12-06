package io.github.xboxbridge.companion;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;

import org.json.JSONObject;

/**
 * Protocolo UDP con el servicio de la laptop (puerto 39393). Todo paquete empieza por "XB1"
 * y una letra de tipo:
 *   D            busqueda (broadcast)           -> H {"name":..}
 *   P {json}     emparejar con codigo           -> A {"ok":..,"token":..}
 *   I token ...  estado del mando (39 bytes)
 *   Q token t8   ping                           -> R t8
 *   J token json estado/ordenes                 -> K json
 *   (laptop ->)  V fuerte debil ms              vibracion
 *   (laptop ->)  E                              token no valido (hay que emparejar otra vez)
 */
final class Net {
    static final int PORT = 39393;

    interface Listener {
        void onHello(String ip, String name);
        void onPairResult(boolean ok, String tokenOrError, String name);
        void onStatus(JSONObject st);
        void onRumble(int strong, int weak, int ms);
        void onUnpaired();
    }

    private final DatagramSocket sock;
    private final Listener listener;
    private volatile InetSocketAddress laptop;
    private volatile byte[] token;           // 8 bytes
    private volatile boolean running = true;
    private int seq;
    private final byte[] inBuf = new byte[39];
    private final ByteBuffer in = ByteBuffer.wrap(inBuf).order(ByteOrder.LITTLE_ENDIAN);

    // Ping: ultimas muestras (ms)
    private final ArrayDeque<Double> rtts = new ArrayDeque<>();
    volatile long lastReply;                 // System.nanoTime() del ultimo paquete de la laptop

    Net(Listener l) throws java.io.IOException {
        listener = l;
        sock = new DatagramSocket();
        sock.setBroadcast(true);
        sock.setTrafficClass(0xB8);          // DSCP EF: "tiempo real" para el router
        Thread rx = new Thread(this::receiveLoop, "xb-rx");
        rx.setPriority(Thread.MAX_PRIORITY);
        rx.setDaemon(true);
        rx.start();
    }

    void close() {
        running = false;
        sock.close();
    }

    void setLaptop(String ip) {
        try {
            laptop = ip == null || ip.isEmpty() ? null
                    : new InetSocketAddress(InetAddress.getByName(ip), PORT);
        } catch (Exception e) {
            laptop = null;
        }
    }

    InetSocketAddress laptop() { return laptop; }

    void setToken(String hex) {
        token = hex == null ? null : hexToBytes(hex);
    }

    boolean ready() { return laptop != null && token != null; }

    // ------------------------------------------------------------------ envio
    private void send(byte[] b, int len, InetSocketAddress to) {
        if (to == null) return;
        try {
            sock.send(new DatagramPacket(b, len, to));
        } catch (Exception ignored) {
        }
    }

    private byte[] header(char kind, int extra) {
        byte[] b = new byte[4 + 8 + extra];
        b[0] = 'X'; b[1] = 'B'; b[2] = '1'; b[3] = (byte) kind;
        System.arraycopy(token, 0, b, 4, 8);
        return b;
    }

    void discover(String directIp) {
        byte[] b = {'X', 'B', '1', 'D'};
        try {
            send(b, 4, new InetSocketAddress(InetAddress.getByName("255.255.255.255"), PORT));
            if (directIp != null && !directIp.isEmpty())
                send(b, 4, new InetSocketAddress(InetAddress.getByName(directIp), PORT));
        } catch (Exception ignored) {
        }
    }

    void pair(String code, String device) {
        try {
            JSONObject o = new JSONObject().put("code", code).put("device", device);
            byte[] js = o.toString().getBytes(StandardCharsets.UTF_8);
            byte[] b = new byte[4 + js.length];
            b[0] = 'X'; b[1] = 'B'; b[2] = '1'; b[3] = 'P';
            System.arraycopy(js, 0, b, 4, js.length);
            send(b, b.length, laptop);
        } catch (Exception ignored) {
        }
    }

    /** Estado completo del mando. changed=true si lo provoco un cambio real. Llamar en un solo hilo. */
    void sendInput(boolean changed, long eventTimeMs, int buttons, int lx, int ly, int rx, int ry,
                   int lt, int rt, int hx, int hy) {
        byte[] tok = token;
        InetSocketAddress to = laptop;
        if (tok == null || to == null) return;
        in.clear();
        in.put((byte) 'X').put((byte) 'B').put((byte) '1').put((byte) 'I');
        in.put(tok);
        in.putInt(++seq);
        in.putInt((int) eventTimeMs);
        in.put((byte) (changed ? 1 : 0));
        in.putInt(buttons);
        in.putShort((short) lx).putShort((short) ly).putShort((short) rx).putShort((short) ry);
        in.putShort((short) lt).putShort((short) rt);
        in.put((byte) hx).put((byte) hy);
        send(inBuf, 39, to);
    }

    void ping() {
        if (!ready()) return;
        byte[] b = header('Q', 8);
        ByteBuffer.wrap(b, 12, 8).order(ByteOrder.LITTLE_ENDIAN).putLong(System.nanoTime());
        send(b, b.length, laptop);
    }

    void json(JSONObject o) {
        if (!ready()) return;
        byte[] js = o.toString().getBytes(StandardCharsets.UTF_8);
        byte[] b = header('J', js.length);
        System.arraycopy(js, 0, b, 12, js.length);
        send(b, b.length, laptop);
    }

    /** {mediana, p95} del ping en ms, o null si no hay datos. */
    synchronized double[] rttStats() {
        if (rtts.size() < 3) return null;
        ArrayList<Double> v = new ArrayList<>(rtts);
        Collections.sort(v);
        return new double[]{v.get(v.size() / 2), v.get(Math.max(0, (int) (v.size() * 0.95) - 1))};
    }

    // ------------------------------------------------------------------ recepcion
    private void receiveLoop() {
        byte[] buf = new byte[4096];
        DatagramPacket p = new DatagramPacket(buf, buf.length);
        while (running) {
            try {
                p.setLength(buf.length);
                sock.receive(p);
            } catch (Exception e) {
                if (!running) return;
                continue;
            }
            int n = p.getLength();
            if (n < 4 || buf[0] != 'X' || buf[1] != 'B' || buf[2] != '1') continue;
            char kind = (char) buf[3];
            String ip = p.getAddress().getHostAddress();
            InetSocketAddress lap = laptop;
            boolean fromLaptop = lap != null && lap.getAddress().equals(p.getAddress());
            if (fromLaptop) lastReply = System.nanoTime();
            try {
                switch (kind) {
                    case 'R':
                        if (n >= 12) {
                            long t0 = ByteBuffer.wrap(buf, 4, 8).order(ByteOrder.LITTLE_ENDIAN).getLong();
                            double ms = (System.nanoTime() - t0) / 1e6;
                            synchronized (this) {
                                rtts.addLast(ms);
                                while (rtts.size() > 40) rtts.removeFirst();
                            }
                        }
                        break;
                    case 'V':
                        if (n >= 8 && fromLaptop) {
                            ByteBuffer bb = ByteBuffer.wrap(buf, 4, 4).order(ByteOrder.LITTLE_ENDIAN);
                            int s = bb.get() & 0xFF, w = bb.get() & 0xFF, ms = bb.getShort() & 0xFFFF;
                            listener.onRumble(s, w, ms);
                        }
                        break;
                    case 'H': {
                        JSONObject o = new JSONObject(new String(buf, 4, n - 4, StandardCharsets.UTF_8));
                        listener.onHello(ip, o.optString("name", ip));
                        break;
                    }
                    case 'A': {
                        JSONObject o = new JSONObject(new String(buf, 4, n - 4, StandardCharsets.UTF_8));
                        boolean ok = o.optBoolean("ok");
                        listener.onPairResult(ok, ok ? o.optString("token") : o.optString("error", "Error"),
                                o.optString("name", ip));
                        break;
                    }
                    case 'K':
                        if (fromLaptop)
                            listener.onStatus(new JSONObject(new String(buf, 4, n - 4, StandardCharsets.UTF_8)));
                        break;
                    case 'E':
                        if (fromLaptop) listener.onUnpaired();
                        break;
                    default:
                }
            } catch (Exception ignored) {
            }
        }
    }

    static byte[] hexToBytes(String h) {
        byte[] b = new byte[8];
        for (int i = 0; i < 8 && 2 * i + 1 < h.length(); i++)
            b[i] = (byte) Integer.parseInt(h.substring(2 * i, 2 * i + 2), 16);
        return b;
    }
}
