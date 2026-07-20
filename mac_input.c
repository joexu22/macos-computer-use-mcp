// mac_input — native mouse control via CoreGraphics CGEvents.
// Built with system clang; links only macOS system frameworks (no deps).
// Requires Accessibility permission for the controlling process to take effect.
//
// usage:
//   mac_input pos
//   mac_input move   X Y
//   mac_input click  X Y [left|right]
//   mac_input double X Y
//   mac_input drag   X1 Y1 X2 Y2
//   mac_input scroll X Y DX DY
#include <ApplicationServices/ApplicationServices.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void moveTo(CGPoint p) {
    CGEventRef mv = CGEventCreateMouseEvent(NULL, kCGEventMouseMoved, p, kCGMouseButtonLeft);
    CGEventPost(kCGHIDEventTap, mv);
    CFRelease(mv);
}

static void clickAt(CGPoint p, CGMouseButton button, int clicks) {
    CGEventType down = (button == kCGMouseButtonRight) ? kCGEventRightMouseDown : kCGEventLeftMouseDown;
    CGEventType up   = (button == kCGMouseButtonRight) ? kCGEventRightMouseUp   : kCGEventLeftMouseUp;
    moveTo(p);
    for (int i = 1; i <= clicks; i++) {
        CGEventRef d = CGEventCreateMouseEvent(NULL, down, p, button);
        CGEventSetIntegerValueField(d, kCGMouseEventClickState, i);
        CGEventPost(kCGHIDEventTap, d);
        CFRelease(d);
        CGEventRef u = CGEventCreateMouseEvent(NULL, up, p, button);
        CGEventSetIntegerValueField(u, kCGMouseEventClickState, i);
        CGEventPost(kCGHIDEventTap, u);
        CFRelease(u);
    }
}

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: mac_input <cmd> args\n"); return 2; }
    const char *cmd = argv[1];

    if (!strcmp(cmd, "pos")) {
        CGEventRef e = CGEventCreate(NULL);
        CGPoint p = CGEventGetLocation(e);
        CFRelease(e);
        printf("%d %d\n", (int)p.x, (int)p.y);
        return 0;
    }
    if (!strcmp(cmd, "move") && argc >= 4) {
        moveTo(CGPointMake(atof(argv[2]), atof(argv[3])));
        return 0;
    }
    if (!strcmp(cmd, "click") && argc >= 4) {
        CGMouseButton b = kCGMouseButtonLeft;
        if (argc >= 5 && !strcmp(argv[4], "right")) b = kCGMouseButtonRight;
        clickAt(CGPointMake(atof(argv[2]), atof(argv[3])), b, 1);
        return 0;
    }
    if (!strcmp(cmd, "double") && argc >= 4) {
        clickAt(CGPointMake(atof(argv[2]), atof(argv[3])), kCGMouseButtonLeft, 2);
        return 0;
    }
    if (!strcmp(cmd, "drag") && argc >= 6) {
        CGPoint a = CGPointMake(atof(argv[2]), atof(argv[3]));
        CGPoint b = CGPointMake(atof(argv[4]), atof(argv[5]));
        CGEventRef d = CGEventCreateMouseEvent(NULL, kCGEventLeftMouseDown, a, kCGMouseButtonLeft);
        CGEventPost(kCGHIDEventTap, d); CFRelease(d);
        CGEventRef m = CGEventCreateMouseEvent(NULL, kCGEventLeftMouseDragged, b, kCGMouseButtonLeft);
        CGEventPost(kCGHIDEventTap, m); CFRelease(m);
        CGEventRef u = CGEventCreateMouseEvent(NULL, kCGEventLeftMouseUp, b, kCGMouseButtonLeft);
        CGEventPost(kCGHIDEventTap, u); CFRelease(u);
        return 0;
    }
    if (!strcmp(cmd, "scroll") && argc >= 6) {
        moveTo(CGPointMake(atof(argv[2]), atof(argv[3])));
        int dx = atoi(argv[4]), dy = atoi(argv[5]);
        CGEventRef s = CGEventCreateScrollWheelEvent(NULL, kCGScrollEventUnitLine, 2, dy, dx);
        CGEventPost(kCGHIDEventTap, s); CFRelease(s);
        return 0;
    }
    fprintf(stderr, "bad args for '%s'\n", cmd);
    return 2;
}
