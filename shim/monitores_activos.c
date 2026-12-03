/* LD_PRELOAD para xfwm4 y para las apps de la sesión: GDK descarta las salidas RandR «disconnected», así que el
 * monitor fantasma VGA-1 no existe para el gestor de ventanas (no deja meter una
 * ventana entera ni maximizarla ahí). Una salida desconectada que tiene un CRTC
 * encendido sí está en uso: se reporta como conectada.
 * Para compilar sin el paquete de desarrollo de Xrandr, la estructura se copia de Xrandr.h
 * ABI estable desde RandR 1.2.
 * En las apps GTK sirve para que menús, listas y diálogos abiertos en el fantasma se
 * queden ahí (sin el shim GTK los encierra en el laptop). Los programas que administran
 * pantallas no lo usan: creerían que se conectó un monitor real. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <string.h>

static const char *const EXCLUIDOS[] = {
    "xfsettingsd", "xfce4-display-settings", "xfce4-power-manager", "xfdesktop", "xfce4-panel", 0
};

static int excluido(void)
{
    static int r = -1;
    if (r < 0) {
        r = 0;
        for (int i = 0; EXCLUIDOS[i]; i++)
            if (!strcmp(program_invocation_short_name, EXCLUIDOS[i]))
                r = 1;
    }
    return r;
}

typedef unsigned long XID;
typedef struct {
    unsigned long timestamp;
    XID crtc;
    char *name;
    int nameLen;
    unsigned long mm_width, mm_height;
    unsigned short connection, subpixel_order;
    int ncrtc;
    XID *crtcs;
    int nclone;
    XID *clones;
    int nmode, npreferred;
    XID *modes;
} XRROutputInfo;

enum { RR_Connected = 0, RR_Disconnected = 1 };

XRROutputInfo *XRRGetOutputInfo(void *dpy, void *res, XID output)
{
    static XRROutputInfo *(*real)(void *, void *, XID);
    if (!real)
        real = (XRROutputInfo *(*)(void *, void *, XID))dlsym(RTLD_NEXT, "XRRGetOutputInfo");
    XRROutputInfo *info = real(dpy, res, output);
    if (info && info->connection == RR_Disconnected && info->crtc != 0 && !excluido()) {
        info->connection = RR_Connected;
        if (!info->mm_width || !info->mm_height) {
            info->mm_width = 423;
            info->mm_height = 238;
        }
    }
    return info;
}

/* ---- Chromium/Brave: hablan XCB directo (no pasan por XRRGetOutputInfo) ----
 * Se marca la secuencia de cada RRGetOutputInfo enviada con xcb_send_request y se corrige
 * su respuesta con la misma regla. El opcode de RANDR se aprende de la respuesta a
 * QueryExtension("RANDR") que el programa pide al arrancar. Estructuras del protocolo X:
 * QueryExtension pide (op 98, largo del nombre en 4, nombre en 8) y responde
 * (presente en 8, opcode en 9); GetOutputInfo responde crtc en 12, mm en 16/20 y
 * connection en 24. */
#include <pthread.h>
#include <stdint.h>
#include <sys/uio.h>

typedef struct { const char *name; int global_id; } xcb_ext;
typedef struct { size_t count; xcb_ext *ext; uint8_t opcode; uint8_t isvoid; } xcb_req;
enum { XCB_RAW = 2, PEND = 64 };

static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static int randr_op = -1;
static unsigned int pend_seq[PEND];
static void *pend_con[PEND];
static uint8_t pend_tipo[PEND]; /* 1 = QueryExtension RANDR, 2 = GetOutputInfo */

static void copiar(const struct iovec *v, size_t n, uint8_t *dst, size_t quiero)
{
    size_t hecho = 0;
    for (size_t i = 0; i < n && hecho < quiero; i++) {
        size_t k = v[i].iov_len < quiero - hecho ? v[i].iov_len : quiero - hecho;
        memcpy(dst + hecho, v[i].iov_base, k);
        hecho += k;
    }
    memset(dst + hecho, 0, quiero - hecho);
}

static void marcar(void *c, unsigned int seq, uint8_t tipo)
{
    pthread_mutex_lock(&mu);
    pend_seq[seq % PEND] = seq;
    pend_con[seq % PEND] = c;
    pend_tipo[seq % PEND] = tipo;
    pthread_mutex_unlock(&mu);
}

unsigned int xcb_send_request(void *c, int flags, struct iovec *vector, const xcb_req *req)
{
    static unsigned int (*real)(void *, int, struct iovec *, const xcb_req *);
    if (!real)
        real = (unsigned int (*)(void *, int, struct iovec *, const xcb_req *))dlsym(RTLD_NEXT, "xcb_send_request");
    uint8_t tipo = 0;
    if (!excluido() && req && !req->isvoid && req->count) {
        if (req->ext && req->ext->name) {
            if (req->opcode == 9 && !strcmp(req->ext->name, "RANDR"))
                tipo = 2;
        } else if (flags & XCB_RAW) {
            uint8_t h[16];
            copiar(vector, req->count, h, sizeof h);
            if (h[0] == 98 && (h[4] | h[5] << 8) == 5 && !memcmp(h + 8, "RANDR", 5))
                tipo = 1;
            else if (randr_op >= 0 && h[0] == randr_op && h[1] == 9)
                tipo = 2;
        }
    }
    unsigned int seq = real(c, flags, vector, req);
    if (tipo && seq)
        marcar(c, seq, tipo);
    return seq;
}

static void corregir(void *c, unsigned int seq, uint8_t *r)
{
    if (!r || r[0] != 1)
        return;
    pthread_mutex_lock(&mu);
    int k = seq % PEND;
    uint8_t tipo = pend_seq[k] == seq && pend_con[k] == c ? pend_tipo[k] : 0;
    if (tipo)
        pend_seq[k] = 0;
    pthread_mutex_unlock(&mu);
    if (tipo == 1 && r[8])
        randr_op = r[9];
    if (tipo == 2 && r[24] == RR_Disconnected) {
        uint32_t crtc, mw, mh;
        memcpy(&crtc, r + 12, 4);
        memcpy(&mw, r + 16, 4);
        memcpy(&mh, r + 20, 4);
        if (crtc) {
            r[24] = RR_Connected;
            if (!mw || !mh) {
                mw = 423;
                mh = 238;
                memcpy(r + 16, &mw, 4);
                memcpy(r + 20, &mh, 4);
            }
        }
    }
}

void *xcb_wait_for_reply(void *c, unsigned int seq, void **e)
{
    static void *(*real)(void *, unsigned int, void **);
    if (!real)
        real = (void *(*)(void *, unsigned int, void **))dlsym(RTLD_NEXT, "xcb_wait_for_reply");
    void *r = real(c, seq, e);
    corregir(c, seq, r);
    return r;
}

int xcb_poll_for_reply(void *c, unsigned int seq, void **reply, void **e)
{
    static int (*real)(void *, unsigned int, void **, void **);
    if (!real)
        real = (int (*)(void *, unsigned int, void **, void **))dlsym(RTLD_NEXT, "xcb_poll_for_reply");
    int ok = real(c, seq, reply, e);
    if (ok && reply)
        corregir(c, seq, *reply);
    return ok;
}
