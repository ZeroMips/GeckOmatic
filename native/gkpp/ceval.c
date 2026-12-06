/*
 * Copyright (c) 2026 Dirk Eibach
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Constant expressions for #if and #print (xa65 operators and priorities). Labels and the program counter are not known to
 * the preprocessor stage: they give an "unsupported" error.
 */
#include <string.h>
#include "gkpp.h"

static const char *g_p;
static const char *g_msg;
static const uint8_t g_prec[18] = { 0, 9, 9, 10, 10, 8, 8, 7, 7, 6, 7, 7, 6, 5, 4, 3, 2, 1 };

static void bad(const char *m) { if (!g_msg) g_msg = m; }
static void sp(void) { while (*g_p == ' ' || *g_p == '\t') g_p++; }
static int hexv(int c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int get_op(int *len)
{
    const char *p = g_p;
    *len = 1;
    switch (*p) {
    case '+': return 1;
    case '-': return 2;
    case '*': return 3;
    case '/': return 4;
    case '>': if (p[1] == '>') { *len = 2; return 5; } if (p[1] == '=') { *len = 2; return 11; } if (p[1] == '<') { *len = 2; return 12; } return 8;
    case '<': if (p[1] == '<') { *len = 2; return 6; } if (p[1] == '=') { *len = 2; return 10; } if (p[1] == '>') { *len = 2; return 12; } return 7;
    case '=': if (p[1] == '=') { *len = 2; return 9; } if (p[1] == '<') { *len = 2; return 10; } if (p[1] == '>') { *len = 2; return 11; } return 9;
    case '!': if (p[1] == '=') { *len = 2; return 12; } return 0;
    case '&': if (p[1] == '&') { *len = 2; return 16; } return 13;
    case '^': return 14;
    case '|': if (p[1] == '|') { *len = 2; return 17; } return 15;
    }
    return 0;
}

static val_t do_op(val_t a, val_t b, int o)
{
    switch (o) {
    case 1: return a + b;
    case 2: return a - b;
    case 3: return a * b;
    case 4: if (!b) { bad("division by zero"); return 0; } return a / b;
    case 5: return b < 16 ? a >> b : 0;
    case 6: return b < 16 ? (val_t)(a << b) : 0;
    case 7: return a < b;
    case 8: return a > b;
    case 9: return a == b;
    case 10: return a <= b;
    case 11: return a >= b;
    case 12: return a != b;
    case 13: return a & b;
    case 14: return a ^ b;
    case 15: return a | b;
    case 16: return a && b;
    case 17: return a || b;
    }
    return 0;
}

static val_t term(int prec);

static val_t primary(void)
{
    val_t v = 0;
    int mf = 1;
    sp();
    while (*g_p == '-') { mf = -mf; g_p++; sp(); }
    if (*g_p == '(') {
        g_p++;
        v = term(0);
        sp();
        if (*g_p != ')') bad("missing )"); else g_p++;
    } else if (*g_p == '$' || *g_p == '%' || (*g_p == '&' && g_p[1] >= '0' && g_p[1] <= '7') || (*g_p >= '0' && *g_p <= '9')) {
        int base = 10, d, any = 0;
        if (*g_p == '$') { base = 16; g_p++; } else if (*g_p == '%') { base = 2; g_p++; } else if (*g_p == '&') { base = 8; g_p++; }
        while ((d = hexv(*g_p)) >= 0 && d < base) { v = v * base + d; g_p++; any = 1; }
        if (!any) bad("bad number");
    } else if (*g_p == '"' || *g_p == '\'') {
        char delim = *g_p++;
        if (*g_p == '\\' && g_p[1]) g_p++;
        v = (unsigned char)*g_p;
        if (*g_p) g_p++;
        if (*g_p == delim) g_p++; else bad("bad character constant");
    } else if (*g_p == '*' || *g_p == '_' || (*g_p >= 'a' && *g_p <= 'z') || (*g_p >= 'A' && *g_p <= 'Z')) {
        bad("unsupported: labels and * in #if/#print (the preprocessor stage knows no labels)");
    } else {
        bad("syntax error in expression");
    }
    return v * mf;
}

static val_t term(int prec)
{
    val_t v = primary(), w;
    for (;;) {
        int o, len;
        sp();
        if (!*g_p || *g_p == ')' || g_msg) break;
        o = get_op(&len);
        if (!o) { bad("syntax error in expression"); break; }
        if (g_prec[o] <= prec) break;
        g_p += len;
        w = term(g_prec[o]);
        v = do_op(v, w, o);
    }
    return v;
}

int const_eval(const char *s, val_t *v)
{
    g_p = s;
    g_msg = NULL;
    *v = term(0);
    sp();
    if (!g_msg && *g_p) bad("unexpected text after the expression");
    if (g_msg) { err_at(g_msg, ""); return -1; }
    return 0;
}
