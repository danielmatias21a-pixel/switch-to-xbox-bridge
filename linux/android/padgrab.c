/*
 * padgrab: lector exclusivo del mando para Android (se ejecuta via `adb shell`).
 *
 *   padgrab /dev/input/eventN [/dev/input/eventM ...]
 *
 * - Abre los dispositivos y los "agarra" (EVIOCGRAB): Android deja de recibir sus
 *   eventos, asi el mando no mueve cosas ni enciende la pantalla del telefono.
 *   (Varios dispositivos: p.ej. el mando y sus botones de sistema "Consumer Control".)
 * - Escribe cada evento en stdout con el formato de `getevent -t`:
 *       [   segundos.microsegundos] TTTT CCCC VVVVVVVV
 *   y vacia el buffer en cada SYN_REPORT (sin retrasos).
 * - Lee ordenes por stdin:  "R <fuerte 0-65535> <debil 0-65535> <ms>\n"  -> vibracion.
 * - Mensajes de estado por stderr ("GRAB ok <ruta>", "GRAB fail <ruta> ...").
 * - La vibracion se aplica al primer dispositivo.
 *
 * Compilar:  aarch64-linux-gnu-gcc -static -O2 -o padgrab padgrab.c
 */
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

#define MAX_DEVS 8

static int fd = -1;  /* primer dispositivo: el que vibra */
static int effect_id = -1;

static void rumble(int strong, int weak, int ms) {
    struct input_event play;
    if (effect_id >= 0) {
        ioctl(fd, EVIOCRMFF, effect_id);
        effect_id = -1;
    }
    if (strong <= 0 && weak <= 0)
        return;
    struct ff_effect e;
    memset(&e, 0, sizeof e);
    e.type = FF_RUMBLE;
    e.id = -1;
    e.u.rumble.strong_magnitude = (unsigned short)(strong > 65535 ? 65535 : strong);
    e.u.rumble.weak_magnitude = (unsigned short)(weak > 65535 ? 65535 : weak);
    e.replay.length = (unsigned short)(ms > 65535 ? 65535 : (ms < 1 ? 1 : ms));
    if (ioctl(fd, EVIOCSFF, &e) < 0) {
        fprintf(stderr, "RUMBLE fail %s\n", strerror(errno));
        return;
    }
    effect_id = e.id;
    memset(&play, 0, sizeof play);
    play.type = EV_FF;
    play.code = (unsigned short)effect_id;
    play.value = 1;
    if (write(fd, &play, sizeof play) < 0)
        fprintf(stderr, "RUMBLE fail %s\n", strerror(errno));
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "uso: %s /dev/input/eventN [/dev/input/eventM ...]\n", argv[0]);
        return 2;
    }
    int ndev = argc - 1 > MAX_DEVS ? MAX_DEVS : argc - 1;
    /* fds[0] = stdin (ordenes); fds[1..ndev] = dispositivos */
    struct pollfd fds[MAX_DEVS + 1];
    fds[0].fd = STDIN_FILENO;
    fds[0].events = POLLIN;
    for (int d = 0; d < ndev; d++) {
        const char *path = argv[d + 1];
        int f = open(path, O_RDWR);
        if (f < 0) {
            f = open(path, O_RDONLY);  /* sin escritura: no habra vibracion */
            if (f < 0) {
                fprintf(stderr, "OPEN fail %s %s\n", path, strerror(errno));
                return 1;
            }
            if (d == 0)
                fprintf(stderr, "RUMBLE unavailable (read-only)\n");
        }
        if (ioctl(f, EVIOCGRAB, (void *)1) == 0)
            fprintf(stderr, "GRAB ok %s\n", path);
        else
            fprintf(stderr, "GRAB fail %s %s\n", path, strerror(errno));
        fds[d + 1].fd = f;
        fds[d + 1].events = POLLIN;
        if (d == 0)
            fd = f;
    }
    fflush(stderr);

    char line[128];
    size_t used = 0;
    int stdin_open = 1;
    for (;;) {
        fds[0].fd = stdin_open ? STDIN_FILENO : -1;  /* fd negativo: poll lo ignora */
        if (poll(fds, (nfds_t)ndev + 1, -1) < 0) {
            if (errno == EINTR)
                continue;
            break;
        }
        int gone = 0;
        for (int d = 1; d <= ndev; d++) {
            if (fds[d].revents & (POLLERR | POLLHUP | POLLNVAL)) {
                gone = 1;  /* el mando se desconecto */
                break;
            }
            if (!(fds[d].revents & POLLIN))
                continue;
            struct input_event ev[64];
            ssize_t n = read(fds[d].fd, ev, sizeof ev);
            if (n <= 0) {
                gone = 1;
                break;
            }
            for (size_t i = 0; i < (size_t)n / sizeof ev[0]; i++) {
                printf("[%8ld.%06ld] %04x %04x %08x\n", (long)ev[i].input_event_sec,
                       (long)ev[i].input_event_usec, ev[i].type, ev[i].code,
                       (unsigned)ev[i].value);
                if (ev[i].type == EV_SYN && ev[i].code == SYN_REPORT)
                    fflush(stdout);
            }
            fflush(stdout);
        }
        if (gone)
            break;
        if (stdin_open && (fds[0].revents & (POLLIN | POLLHUP))) {
            ssize_t n = read(STDIN_FILENO, line + used, sizeof line - 1 - used);
            if (n <= 0) {
                stdin_open = 0;  /* sin ordenes: seguimos leyendo el mando */
                continue;
            }
            used += (size_t)n;
            line[used] = 0;
            char *nl;
            while ((nl = strchr(line, '\n')) != NULL) {
                *nl = 0;
                int s, w, ms;
                if (sscanf(line, "R %d %d %d", &s, &w, &ms) == 3)
                    rumble(s, w, ms);
                memmove(line, nl + 1, used - (size_t)(nl + 1 - line) + 1);
                used -= (size_t)(nl + 1 - line);
            }
            if (used >= sizeof line - 1)
                used = 0;  /* linea demasiado larga: descartar */
        }
    }
    if (effect_id >= 0)
        ioctl(fd, EVIOCRMFF, effect_id);
    for (int d = 1; d <= ndev; d++)
        close(fds[d].fd);
    return 0;
}
