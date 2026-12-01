//
// Copyright (c) 2026 Dirk Eibach
// SPDX-License-Identifier: BSD-2-Clause
//
// ged: a small full-screen text editor for GeckOS in the style of nano (docs/GECKOS-SDK.md).
//
//   ged [file]
//
// Needs a VT100/ANSI terminal of 80x24 on the console. Keys: arrows, Home, End, PgUp, PgDn, Del, Backspace, Tab, Enter;
// ^O write out, ^X exit, ^W search, ^K cut line, ^U paste, ^A / ^E start / end of line, ^Y / ^V page up / down, ^G position, ^L redraw
// (^B ^F ^P ^N move, ^D delete). The text is a gap buffer of MAXTEXT bytes; a longer file is refused, not truncated.
// A save writes GED.TMP next to the file, deletes the old file and renames: a full disk never loses the old version.
// The screen is drawn from a shadow copy: only changed characters are sent; scrolling uses the terminal's scroll region.

#include <string.h>
#include "gk.h"

#define COLS 80
#define TROWS 21 /* text rows: screen rows 2..22 */
#define ROW_MSG 23
#define ROW_HELP 24
#ifndef MAXTEXT
#define MAXTEXT 22000u
#endif
#define CUTMAX 1000u
#define NAMEMAX 40
#define GK_E_NOFILE_FS (-96) /* what fsfat returns for a missing file */

enum { K_NONE = 0, K_UP = 256, K_DOWN, K_LEFT, K_RIGHT, K_HOME, K_END, K_PGUP, K_PGDN, K_DEL, K_TOP, K_BOTTOM };

static char text[MAXTEXT]; /* gap buffer: text[0..gs) and text[ge..MAXTEXT); the cursor is at gs */
static unsigned gs, ge = MAXTEXT;
static char name[NAMEMAX + 1];
static unsigned char modified;

static unsigned top;  /* position of the first line on the screen */
static int crow;      /* screen row of the cursor (0..TROWS-1) */
static unsigned left; /* first column shown */
static unsigned ccol; /* column of the cursor in the text */
static unsigned goal; /* wanted column for up/down */
static unsigned char goal_valid;
static unsigned char full, rowdirty, recenter_f, tdirty, msgdirty, msgshown;
static signed char scr;
static char shadow[TROWS][COLS], rowbuf[COLS];
static char cutbuf[CUTMAX];
static unsigned cutlen;
static unsigned char lastcut, prevcut;
static const char *msg = "";
static char mbuf[COLS];
static char findbuf[NAMEMAX + 1];

// ---- output (one gk_write per key) ----

static unsigned char ob[250];
static unsigned char on;

static void flush(void) {
    unsigned char o = 0;
    while (o < on) {
        int n = gk_write(GK_STDOUT, ob + o, on - o);
        if (n <= 0)
            break;
        o += n;
    }
    on = 0;
}
static void oc(char c) {
    if (on == sizeof ob)
        flush();
    ob[on++] = c;
}
static void os(const char *s) {
    while (*s)
        oc(*s++);
}
static void onum(unsigned n) {
    if (n >= 10)
        oc('0' + n / 10);
    oc('0' + n % 10);
}
static void cup(unsigned r, unsigned c) {
    os("\033[");
    onum(r);
    oc(';');
    onum(c);
    oc('H');
}

static void quit_screen(void) {
    os("\033[r\033[0m\033[2J");
    cup(1, 1);
    flush();
}

// ---- keys ----

static int rawkey(void) {
    int c = gk_getc(GK_STDIN);
    if (c < 0) { /* the console is gone */
        quit_screen();
        gk_exit(1);
    }
    return c;
}

static int getkey(void) {
    int c = rawkey(), v = 0, p1 = 0;
    if (c != 27)
        return c;
    c = rawkey();
    if (c == '\\')
        return K_TOP;
    if (c == '/')
        return K_BOTTOM;
    if (c != '[' && c != 'O')
        return K_NONE;
    for (;;) {
        c = rawkey();
        if (c >= '0' && c <= '9') {
            v = v * 10 + c - '0';
        } else if (c == ';') {
            if (!p1)
                p1 = v;
            v = 0;
        } else
            break;
    }
    if (p1)
        v = p1;
    switch (c) {
    case 'A': return K_UP;
    case 'B': return K_DOWN;
    case 'C': return K_RIGHT;
    case 'D': return K_LEFT;
    case 'H': return K_HOME;
    case 'F': return K_END;
    case '~':
        switch (v) {
        case 1: case 7: return K_HOME;
        case 4: case 8: return K_END;
        case 3: return K_DEL;
        case 5: return K_PGUP;
        case 6: return K_PGDN;
        }
    }
    return K_NONE;
}

// ---- the gap buffer ----

static unsigned len(void) {
    return MAXTEXT - (ge - gs);
}
static char at(unsigned p) {
    return p < gs ? text[p] : text[p + (ge - gs)];
}
static unsigned line_start(unsigned p) {
    while (p && at(p - 1) != '\n')
        p--;
    return p;
}
static unsigned line_end(unsigned p) {
    unsigned n = len();
    while (p < n && at(p) != '\n')
        p++;
    return p;
}
static unsigned next_col(unsigned c, char ch) {
    if (ch == '\t')
        return (c | 7) + 1;
    return ch == '\r' ? c : c + 1;
}
static unsigned col_of(unsigned ls, unsigned pos) {
    unsigned c = 0;
    for (; ls < pos; ls++)
        c = next_col(c, at(ls));
    return c;
}
static unsigned pos_at_col(unsigned ls, unsigned want) {
    unsigned c = 0, n = len();
    char ch;
    while (ls < n && (ch = at(ls)) != '\n' && c < want) {
        c = next_col(c, ch);
        ls++;
    }
    return ls;
}
static void move_gap(unsigned pos) {
    unsigned n;
    if (pos < gs) {
        n = gs - pos;
        memmove(text + ge - n, text + pos, n);
        gs = pos;
        ge -= n;
    } else if (pos > gs) {
        n = pos - gs;
        memmove(text + gs, text + ge, n);
        gs += n;
        ge += n;
    }
}
static void touch(void) {
    if (!modified) {
        modified = 1;
        tdirty = 1;
    }
}

// ---- messages ----

static void say(const char *m) {
    msg = m;
    msgdirty = 1;
}
static char *putu(char *d, unsigned v) {
    char t[6];
    unsigned char n = 0;
    do {
        t[n++] = '0' + v % 10;
        v /= 10;
    } while (v);
    while (n)
        *d++ = t[--n];
    return d;
}
static char *puts_(char *d, const char *s) {
    while (*s)
        *d++ = *s++;
    return d;
}
static void say_err(const char *what, int e) {
    char *d = puts_(mbuf, what);
    d = puts_(d, " (error ");
    if (e < 0) {
        *d++ = '-';
        e = -e;
    }
    d = putu(d, e);
    *d++ = ')';
    *d = 0;
    say(mbuf);
}

// ---- drawing ----

static void draw_title(void) {
    char t[COLS + 1];
    char *d = t;
    unsigned n;
    d = puts_(d, "  ged    File: ");
    n = strlen(name);
    if (n > 40)
        n = 40;
    if (n) {
        memcpy(d, name, n);
        d += n;
    } else
        d = puts_(d, "New Buffer");
    if (modified)
        d = puts_(d, "    Modified");
    while (d < t + COLS)
        *d++ = ' ';
    cup(1, 1);
    os("\033[7m");
    for (n = 0; n < COLS; n++)
        oc(t[n]);
    os("\033[0m");
}
static void draw_help(void) {
    cup(ROW_HELP, 1);
    os("\033[7m^O\033[0m Save \033[7m^X\033[0m Exit \033[7m^W\033[0m Find \033[7m^K\033[0m Cut \033[7m^U\033[0m Paste "
       "\033[7m^A^E\033[0m Home/End \033[7m^Y^V\033[0m Page \033[7m^G\033[0m Pos \033[7m^L\033[0m Redraw\033[K");
}

// the row for the line at p into rowbuf (columns left..left+COLS-1); returns the start of the next line, len+1 after the last
static unsigned render_row(unsigned p) {
    unsigned n = len(), c = 0, e;
    char ch;
    memset(rowbuf, ' ', COLS);
    while (p < n) {
        ch = at(p++);
        if (ch == '\n')
            return p;
        if (ch == '\r')
            continue;
        if (ch == '\t') {
            c = (c | 7) + 1;
        } else {
            if (c >= left && c < left + COLS)
                rowbuf[c - left] = (ch >= 32 && ch < 127) ? ch : '?';
            c++;
        }
        if (c >= left + COLS) {
            e = line_end(p);
            return e < n ? e + 1 : n + 1;
        }
    }
    return n + 1;
}

static void draw_row(unsigned i) {
    unsigned f = 0, l = COLS, k;
    char *s = shadow[i];
    while (f < COLS && s[f] == rowbuf[f])
        f++;
    if (f == COLS)
        return;
    while (rowbuf[l - 1] == s[l - 1])
        l--;
    cup(i + 2, f + 1);
    for (k = f; k < l; k++)
        oc(rowbuf[k]);
    memcpy(s + f, rowbuf + f, l - f);
}

static void draw_all(void) {
    unsigned p = top, n = len(), i;
    if (scr > 0) { /* the text moved up one line: scroll the region */
        cup(TROWS + 1, 1);
        os("\033D");
        memmove(shadow[0], shadow[1], (TROWS - 1) * COLS);
        memset(shadow[TROWS - 1], ' ', COLS);
    } else if (scr < 0) {
        cup(2, 1);
        os("\033M");
        memmove(shadow[1], shadow[0], (TROWS - 1) * COLS);
        memset(shadow[0], ' ', COLS);
    }
    scr = 0;
    for (i = 0; i < TROWS; i++) {
        if (p <= n)
            p = render_row(p);
        else
            memset(rowbuf, ' ', COLS);
        draw_row(i);
    }
}

static void redraw_screen(void) {
    os("\033[2J\033[2;22r");
    memset(shadow, ' ', sizeof shadow);
    draw_title();
    draw_help();
    tdirty = 0;
    full = 1;
    msgdirty = 1;
}

static void recenter(unsigned ls) {
    unsigned p = ls, n = 0;
    while (n < TROWS / 2 && p) {
        p = line_start(p - 1);
        n++;
    }
    top = p;
    crow = n;
}

static void update(void) {
    unsigned ls = line_start(gs);
    unsigned oldleft = left;
    ccol = col_of(ls, gs);
    if (ccol < left || ccol >= left + COLS)
        left = ccol < COLS ? 0 : (ccol / 40) * 40 - 20;
    if (left != oldleft)
        full = 1;
    if (recenter_f) {
        recenter(ls);
        recenter_f = 0;
        full = 1;
    } else if (crow < 0) {
        top = ls;
        crow = 0;
        scr = -1;
        full = 1;
    } else if (crow >= TROWS) {
        top = line_end(top) + 1;
        crow = TROWS - 1;
        scr = 1;
        full = 1;
    }
    if (tdirty) {
        draw_title();
        tdirty = 0;
    }
    if (full) {
        draw_all();
        full = 0;
        rowdirty = 0;
    } else if (rowdirty) {
        render_row(ls);
        draw_row(crow);
        rowdirty = 0;
    }
    if (msgdirty) {
        cup(ROW_MSG, 1);
        if (msg[0]) {
            os("\033[7m");
            os(msg);
            os("\033[0m");
        }
        os("\033[K");
        msgdirty = 0;
        msgshown = msg[0] != 0;
    }
    cup(crow + 2, ccol - left + 1);
    flush();
}

// ---- file ----

static int missing(int e) { /* a missing file: -36 in the documentation, -96 from fsfat */
    return e == GK_E_FNOFIL || e == GK_E_NOFILE_FS;
}
static int wr_all(int fd, const char *b, unsigned n) {
    while (n) {
        int w = gk_write(fd, b, n > 1024 ? 1024 : n);
        if (w <= 0)
            return w < 0 ? w : -1;
        b += w;
        n -= w;
    }
    return 0;
}
static int open_retry(const char *n, char mode) {
    int k, fd = GK_E_FLOCKED;
    for (k = 0; k < 400 && fd == GK_E_FLOCKED; k++) {
        fd = gk_open(n, mode);
        if (fd == GK_E_FLOCKED)
            gk_yield();
    }
    return fd;
}
static int fcmd_retry(char op, const char *n) {
    int k, r = GK_E_FLOCKED;
    for (k = 0; k < 400 && r == GK_E_FLOCKED; k++) {
        r = gk_fcmd(op, n);
        if (r == GK_E_FLOCKED)
            gk_yield();
    }
    return r;
}

// 0 or an error; on a failed rename the text stays in GED.TMP (the message says so)
static int save(const char *path) {
    char tmp[NAMEMAX + 12], blk[2 * NAMEMAX + 24], *d;
    unsigned k, dir = 0;
    int fd, r;
    for (k = 0; path[k]; k++)
        if (path[k] == ':' || path[k] == '/')
            dir = k + 1;
    memcpy(tmp, path, dir);
    strcpy(tmp + dir, "GED.TMP");
    gk_fcmd(GK_FC_DELETE, tmp); /* a leftover of an earlier failure */
    fd = open_retry(tmp, GK_OPEN_WR);
    if (fd < 0)
        return fd;
    r = wr_all(fd, text, gs);
    if (!r)
        r = wr_all(fd, text + ge, MAXTEXT - ge);
    gk_close(fd);
    if (r) {
        fcmd_retry(GK_FC_DELETE, tmp);
        return r;
    }
    r = fcmd_retry(GK_FC_DELETE, path);
    if (r < 0 && !missing(r))
        return r;
    d = puts_(blk, tmp);
    *d++ = 0;
    d = puts_(d, path + dir);
    *d++ = 0;
    *d = 0;
    r = fcmd_retry(GK_FC_RENAME, blk);
    if (r < 0) {
        say_err("Rename failed, text is in GED.TMP", r);
        return 1; /* reported */
    }
    return 0;
}

// 0 loaded (or a new file), 1 failed (printed)
static int load(const char *path) {
    unsigned total = 0;
    char probe;
    int fd = gk_open(path, GK_OPEN_RD), n = 0;
    if (missing(fd)) {
        say("New File");
        return 0;
    }
    if (fd < 0)
        return fd;
    while (total < MAXTEXT && (n = gk_read(fd, text + total, MAXTEXT - total)) > 0)
        total += n;
    if (total == MAXTEXT && gk_read(fd, &probe, 1) > 0) {
        gk_close(fd);
        return -1000;
    }
    gk_close(fd);
    if (n < 0)
        return n;
    ge = MAXTEXT - total;
    memmove(text + ge, text, total);
    gs = 0;
    {
        char *d = puts_(mbuf, "Read ");
        d = putu(d, total);
        d = puts_(d, " bytes");
        *d = 0;
        say(mbuf);
    }
    return 0;
}

// ---- commands ----

static int prompt(const char *label, char *buf, unsigned max) {
    unsigned n = strlen(buf);
    int k;
    for (;;) {
        cup(ROW_MSG, 1);
        os(label);
        os(buf);
        os("\033[K");
        flush();
        k = getkey();
        if (k == 13 || k == 10) {
            say("");
            return 1;
        }
        if (k == 3 || k == 7) {
            say("Cancelled");
            return 0;
        }
        if ((k == 8 || k == 127) && n)
            buf[--n] = 0;
        else if (k >= 32 && k < 127 && n < max) {
            buf[n++] = k;
            buf[n] = 0;
        }
    }
}

static int do_save(void) {
    char nb[NAMEMAX + 1];
    int r;
    strcpy(nb, name);
    if (!prompt("File Name to Write: ", nb, NAMEMAX) || !nb[0])
        return 0;
    say("Writing ...");
    msgdirty = 0;
    cup(ROW_MSG, 1);
    os("\033[7mWriting ...\033[0m\033[K");
    flush();
    r = save(nb);
    if (r == 1) /* the rename failed: the message is set, the text is in GED.TMP, the buffer stays modified */
        return 0;
    if (r) {
        say_err("Write failed", r);
        return 0;
    }
    {
        char *d = puts_(mbuf, "Wrote ");
        d = putu(d, len());
        d = puts_(d, " bytes");
        *d = 0;
        say(mbuf);
    }
    strcpy(name, nb);
    modified = 0;
    tdirty = 1;
    return 1;
}

static void do_search(void) {
    char nb[NAMEMAX + 1];
    unsigned m, n = len(), p;
    nb[0] = 0;
    if (!prompt(findbuf[0] ? "Search (Enter = again): " : "Search: ", nb, NAMEMAX))
        return;
    if (nb[0])
        strcpy(findbuf, nb);
    m = strlen(findbuf);
    if (!m)
        return;
    for (p = gs + 1; p + m <= n; p++) {
        unsigned i = 0;
        while (i < m && at(p + i) == findbuf[i])
            i++;
        if (i == m)
            goto found;
    }
    for (p = 0; p <= gs && p + m <= n; p++) {
        unsigned i = 0;
        while (i < m && at(p + i) == findbuf[i])
            i++;
        if (i == m) {
            say("Search wrapped");
            goto found;
        }
    }
    say("Not found");
    return;
found:
    move_gap(p);
    recenter_f = 1;
}

static void do_position(void) {
    unsigned n = len(), p, l = 1, t = 1;
    char *d;
    for (p = 0; p < n; p++)
        if (at(p) == '\n') {
            t++;
            if (p < gs)
                l++;
        }
    d = puts_(mbuf, "line ");
    d = putu(d, l);
    *d++ = '/';
    d = putu(d, t);
    d = puts_(d, ", col ");
    d = putu(d, ccol + 1);
    d = puts_(d, ", ");
    d = putu(d, gs);
    *d++ = '/';
    d = putu(d, n);
    d = puts_(d, " bytes");
    *d = 0;
    say(mbuf);
}

static void step_up(void) {
    unsigned ls = line_start(gs), pls;
    if (!ls)
        return;
    if (!goal_valid) {
        goal = col_of(ls, gs);
        goal_valid = 1;
    }
    pls = line_start(ls - 1);
    move_gap(pos_at_col(pls, goal));
    crow--;
}
static void step_down(void) {
    unsigned e = line_end(gs), ls;
    if (e >= len())
        return;
    if (!goal_valid) {
        ls = line_start(gs);
        goal = col_of(ls, gs);
        goal_valid = 1;
    }
    move_gap(pos_at_col(e + 1, goal));
    crow++;
}

static void insert_char(char c) {
    if (gs == ge) {
        say("Buffer full");
        return;
    }
    text[gs++] = c;
    touch();
}

static void do_cut(void) {
    unsigned ls = line_start(gs), le = line_end(gs), n = len(), cnt, i;
    if (le < n)
        le++;
    cnt = le - ls;
    if (!cnt)
        return;
    if (!prevcut)
        cutlen = 0;
    if (cutlen + cnt > CUTMAX) {
        say("Cut buffer full (max 1000 bytes)");
        return;
    }
    for (i = 0; i < cnt; i++)
        cutbuf[cutlen + i] = at(ls + i);
    cutlen += cnt;
    move_gap(ls);
    ge += cnt;
    touch();
    full = 1;
    lastcut = 1;
}

static void do_paste(void) {
    if (!cutlen) {
        say("Cut buffer is empty");
        return;
    }
    if (ge - gs < cutlen) {
        say("Buffer full");
        return;
    }
    memcpy(text + gs, cutbuf, cutlen);
    gs += cutlen;
    touch();
    recenter_f = 1;
}

// 1: exit
static int handle(int k) {
    unsigned i;
    int vertical = (k == K_UP || k == K_DOWN || k == 16 || k == 14);
    if (!vertical)
        goal_valid = 0;
    switch (k) {
    case K_UP: case 16:
        step_up();
        break;
    case K_DOWN: case 14:
        step_down();
        break;
    case K_LEFT: case 2:
        if (gs) {
            if (at(gs - 1) == '\n')
                crow--;
            gs--;
            ge--;
            text[ge] = text[gs];
        }
        break;
    case K_RIGHT: case 6:
        if (ge < MAXTEXT) {
            if (text[ge] == '\n')
                crow++;
            text[gs] = text[ge];
            gs++;
            ge++;
        }
        break;
    case K_HOME: case 1:
        move_gap(line_start(gs));
        break;
    case K_END: case 5:
        move_gap(line_end(gs));
        break;
    case K_PGUP: case 25:
        for (i = 0; i < TROWS - 1; i++)
            step_up();
        recenter_f = 1;
        break;
    case K_PGDN: case 22:
        for (i = 0; i < TROWS - 1; i++)
            step_down();
        recenter_f = 1;
        break;
    case K_TOP:
        move_gap(0);
        recenter_f = 1;
        break;
    case K_BOTTOM:
        move_gap(len());
        recenter_f = 1;
        break;
    case 8: case 127: /* backspace */
        if (gs) {
            if (at(gs - 1) == '\n') {
                crow--;
                full = 1;
            } else
                rowdirty = 1;
            gs--;
            touch();
        }
        break;
    case K_DEL: case 4:
        if (ge < MAXTEXT) {
            if (text[ge] == '\n')
                full = 1;
            else
                rowdirty = 1;
            ge++;
            touch();
        }
        break;
    case 13: case 10:
        insert_char('\n');
        crow++;
        full = 1;
        break;
    case 9:
        insert_char('\t');
        rowdirty = 1;
        break;
    case 11:
        do_cut();
        break;
    case 21:
        do_paste();
        break;
    case 15:
        do_save();
        break;
    case 23:
        do_search();
        break;
    case 7:
        do_position();
        break;
    case 12:
        redraw_screen();
        break;
    case 24:
        if (modified) {
            int a;
            cup(ROW_MSG, 1);
            os("\033[7mSave modified buffer? (Y/N, ^C cancels)\033[0m\033[K");
            flush();
            do
                a = getkey();
            while (a != 'y' && a != 'Y' && a != 'n' && a != 'N' && a != 3);
            say("");
            if (a == 3)
                return 0;
            if ((a == 'y' || a == 'Y') && !do_save())
                return 0;
        }
        return 1;
    default:
        if (k >= 32 && k < 127) {
            insert_char(k);
            rowdirty = 1;
        }
    }
    return 0;
}

int main(int argc, char **argv) {
    int k, prev = 0, r;
    if (argc > 1) {
        if (strlen(argv[1]) > NAMEMAX) {
            gk_write(GK_STDOUT, "ged: name too long\r\n", 20);
            return 1;
        }
        strcpy(name, argv[1]);
        r = load(name);
        if (r == -1000) {
            gk_write(GK_STDOUT, "ged: file too large (22000 bytes at most)\r\n", 43);
            return 1;
        }
        if (r < 0) {
            gk_write(GK_STDOUT, "ged: cannot read the file\r\n", 27);
            return 1;
        }
    }
    redraw_screen();
    for (;;) {
        update();
        k = getkey();
        if (k == 10 && prev == 13) { /* CR LF from a pasted DOS line end */
            prev = 0;
            continue;
        }
        prev = k;
        if (msgshown) {
            say("");
        }
        prevcut = lastcut;
        lastcut = 0;
        if (handle(k))
            break;
    }
    quit_screen();
    return 0;
}
