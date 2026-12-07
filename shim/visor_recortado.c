// El visor es una capa de video: nace vacío hasta que M2 aplica su recorte.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <X11/Xatom.h>
#include <X11/Xutil.h>
#include <X11/extensions/shape.h>

static void preparar_ventana(Display *display, Window window)
{
    Bool recortada, borde;
    int x, y, bx, by;
    unsigned int ancho, alto, ba, bh;
    if (XShapeQueryExtents(display, window, &recortada, &x, &y, &ancho, &alto,
                           &borde, &bx, &by, &ba, &bh) && !recortada) {
        // XFCE debe dejar el foco en la aplicación local al reconectar el visor.
        XWMHints *hints = XGetWMHints(display, window);
        XWMHints sin_foco = {0};
        XWMHints *ajustes = hints ? hints : &sin_foco;
        ajustes->flags |= InputHint;
        ajustes->input = False;
        XSetWMHints(display, window, ajustes);
        if (hints)
            XFree(hints);
        unsigned long sin_activacion = 0;
        Atom tiempo = XInternAtom(display, "_NET_WM_USER_TIME", False);
        XChangeProperty(display, window, tiempo, XA_CARDINAL, 32, PropModeReplace,
                        (unsigned char *)&sin_activacion, 1);
        Atom estados[] = {
            XInternAtom(display, "_NET_WM_STATE_SKIP_TASKBAR", False),
            XInternAtom(display, "_NET_WM_STATE_SKIP_PAGER", False),
        };
        Atom estado = XInternAtom(display, "_NET_WM_STATE", False);
        XChangeProperty(display, window, estado, XA_ATOM, 32, PropModeAppend,
                        (unsigned char *)estados, sizeof(estados) / sizeof(estados[0]));
        XShapeCombineRectangles(display, window, ShapeInput, 0, 0, NULL, 0, ShapeSet, Unsorted);
        XShapeCombineRectangles(display, window, ShapeBounding, 0, 0, NULL, 0, ShapeSet, Unsorted);
    }
}

int XMapWindow(Display *display, Window window)
{
    int (*mapear)(Display *, Window) = dlsym(RTLD_NEXT, "XMapWindow");
    preparar_ventana(display, window);
    return mapear(display, window);
}

int XMapRaised(Display *display, Window window)
{
    int (*mapear)(Display *, Window) = dlsym(RTLD_NEXT, "XMapRaised");
    preparar_ventana(display, window);
    return mapear(display, window);
}
