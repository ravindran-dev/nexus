package org.nexus.core

/**
 * Minimal strict JSON parser + NEXUS canonical encoder (protocol 1.0).
 * Canonical form (must match core/nexus/protocol/canonical.py exactly):
 * UTF-8, keys sorted, no whitespace, integers only (|n| < 2^53), no floats,
 * strings escaped like Python json.dumps(ensure_ascii=False).
 */
class JsonException(msg: String) : IllegalArgumentException(msg)

object Json {
    const val MAX_SAFE = 9007199254740991L

    fun parse(text: String): Any? {
        val p = Parser(text)
        val v = p.value(0)
        p.ws()
        if (p.i != text.length) throw JsonException("trailing data at ${p.i}")
        return v
    }

    private class Parser(val s: String) {
        var i = 0
        fun ws() { while (i < s.length && s[i] in " \t\r\n") i++ }
        fun value(depth: Int): Any? {
            if (depth > 32) throw JsonException("too deep")
            ws()
            if (i >= s.length) throw JsonException("unexpected end")
            return when (val c = s[i]) {
                '{' -> obj(depth)
                '[' -> arr(depth)
                '"' -> str()
                't' -> lit("true", true)
                'f' -> lit("false", false)
                'n' -> lit("null", null)
                else -> if (c == '-' || c.isDigit()) num() else throw JsonException("bad char '$c' at $i")
            }
        }
        fun lit(w: String, v: Any?): Any? { if (!s.startsWith(w, i)) throw JsonException("bad literal at $i"); i += w.length; return v }
        fun num(): Any {
            val st = i
            if (s[i] == '-') i++
            while (i < s.length && s[i].isDigit()) i++
            if (i < s.length && s[i] in ".eE") {
                while (i < s.length && s[i] in "+-.eE0123456789") i++
                return s.substring(st, i).toDouble() // floats are parsed but rejected by canonical()
            }
            val t = s.substring(st, i)
            if (t == "-" || t.isEmpty()) throw JsonException("bad number at $st")
            return t.toLongOrNull() ?: throw JsonException("integer overflow")
        }
        fun str(): String {
            i++
            val sb = StringBuilder()
            while (true) {
                if (i >= s.length) throw JsonException("unterminated string")
                val c = s[i++]
                when {
                    c == '"' -> return sb.toString()
                    c == '\\' -> {
                        when (val e = s[i++]) {
                            '"' -> sb.append('"'); '\\' -> sb.append('\\'); '/' -> sb.append('/')
                            'b' -> sb.append('\b'); 'f' -> sb.append('\u000c'); 'n' -> sb.append('\n')
                            'r' -> sb.append('\r'); 't' -> sb.append('\t')
                            'u' -> { sb.append(s.substring(i, i + 4).toInt(16).toChar()); i += 4 }
                            else -> throw JsonException("bad escape \\$e")
                        }
                    }
                    c < ' ' -> throw JsonException("control char in string")
                    else -> sb.append(c)
                }
            }
        }
        fun obj(depth: Int): Map<String, Any?> {
            i++
            val m = LinkedHashMap<String, Any?>()
            ws()
            if (s[i] == '}') { i++; return m }
            while (true) {
                ws()
                if (s[i] != '"') throw JsonException("expected key at $i")
                val k = str()
                ws()
                if (s[i++] != ':') throw JsonException("expected ':' at $i")
                if (m.containsKey(k)) throw JsonException("duplicate key $k")
                m[k] = value(depth + 1)
                ws()
                when (s[i++]) { ',' -> continue; '}' -> return m; else -> throw JsonException("expected ',' or '}'") }
            }
        }
        fun arr(depth: Int): List<Any?> {
            i++
            val l = ArrayList<Any?>()
            ws()
            if (s[i] == ']') { i++; return l }
            while (true) {
                l.add(value(depth + 1))
                ws()
                when (s[i++]) { ',' -> continue; ']' -> return l; else -> throw JsonException("expected ',' or ']'") }
            }
        }
    }

    fun canonical(v: Any?): String = StringBuilder().also { enc(v, it, 0) }.toString()

    private fun enc(v: Any?, sb: StringBuilder, depth: Int) {
        if (depth > 16) throw JsonException("nesting too deep")
        when (v) {
            null -> sb.append("null")
            is Boolean -> sb.append(if (v) "true" else "false")
            is Int, is Long -> { val n = (v as Number).toLong(); if (n > MAX_SAFE || n < -MAX_SAFE) throw JsonException("int range"); sb.append(n) }
            is Double, is Float -> throw JsonException("floats are not allowed in signed content")
            is String -> quote(v, sb)
            is Map<*, *> -> {
                sb.append('{')
                val keys = v.keys.map { it as? String ?: throw JsonException("non-string key") }.sorted()
                keys.forEachIndexed { idx, k -> if (idx > 0) sb.append(','); quote(k, sb); sb.append(':'); enc(v[k], sb, depth + 1) }
                sb.append('}')
            }
            is List<*> -> { sb.append('['); v.forEachIndexed { idx, x -> if (idx > 0) sb.append(','); enc(x, sb, depth + 1) }; sb.append(']') }
            else -> throw JsonException("unsupported type ${v::class.simpleName}")
        }
    }

    private fun quote(s: String, sb: StringBuilder) {
        sb.append('"')
        var k = 0
        while (k < s.length) {
            val c = s[k]
            if (Character.isHighSurrogate(c)) {
                if (k + 1 >= s.length || !Character.isLowSurrogate(s[k + 1])) throw JsonException("lone surrogate")
                sb.append(c).append(s[k + 1]); k += 2; continue
            }
            if (Character.isLowSurrogate(c)) throw JsonException("lone surrogate")
            when (c) {
                '"' -> sb.append("\\\""); '\\' -> sb.append("\\\\"); '\n' -> sb.append("\\n"); '\r' -> sb.append("\\r")
                '\t' -> sb.append("\\t"); '\b' -> sb.append("\\b"); '\u000c' -> sb.append("\\f")
                else -> if (c < ' ') sb.append(String.format("\\u%04x", c.code)) else sb.append(c)
            }
            k++
        }
        sb.append('"')
    }
}
