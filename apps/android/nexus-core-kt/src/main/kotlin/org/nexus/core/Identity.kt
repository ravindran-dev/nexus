package org.nexus.core

import org.nexus.core.Crypto.toHex
import java.util.Base64

/** A device's long-term Ed25519 identity. node_id and fingerprint are derived exactly as in identity.py. */
class Identity(private val seed: ByteArray) {
    init { require(seed.size == 32) }
    val publicKeyHex: String = Crypto.ed25519Public(seed).toHex()
    val nodeId: String = nodeIdOf(publicKeyHex)
    val fingerprint: String = fingerprintOf(publicKeyHex)
    fun sign(msg: ByteArray): ByteArray = Crypto.sign(seed, msg)
    fun seedHex(): String = seed.toHex()

    companion object {
        fun generate() = Identity(Crypto.randomBytes(32))
        fun fromSeedHex(h: String) = Identity(Crypto.hex(h))
        fun nodeIdOf(pubHex: String): String = Crypto.sha256(Crypto.hex(pubHex)).toHex().substring(0, 32)
        fun fingerprintOf(pubHex: String): String =
            Crypto.sha256("nexus-fp".toByteArray() + Crypto.hex(pubHex)).toHex().substring(0, 20).uppercase().chunked(4).joinToString("-")
    }
}

data class GroupConfig(val groupId: String, val name: String, val adminPublicKey: String, val adminName: String = "Group administrator") {
    val adminNodeId: String get() = Identity.nodeIdOf(adminPublicKey)
    fun toMap(): Map<String, Any?> = mapOf("group_id" to groupId, "name" to name, "admin_public_key" to adminPublicKey, "admin_name" to adminName)
    companion object {
        fun fromMap(m: Map<*, *>) = GroupConfig(m["group_id"] as String, m["name"] as String, m["admin_public_key"] as String,
            (m["admin_name"] as? String)?.take(80) ?: "Group administrator")
    }
}

class JoinCodeException(msg: String) : IllegalArgumentException(msg)

/** `NEXUS1:` + base64url(JSON {v, g, n, k, an, a:[ip:port]}) - produced by NexusNode.join_code() in node.py. */
object JoinCode {
    const val PREFIX = "NEXUS1:"
    fun parse(code: String): Pair<GroupConfig, List<String>> {
        val c = code.trim()
        if (!c.startsWith(PREFIX)) throw JoinCodeException("This is not a NEXUS join code")
        try {
            val raw = c.substring(PREFIX.length).replace("\\s".toRegex(), "")
            val m = Json.parse(String(Base64.getUrlDecoder().decode(raw.trimEnd('=')), Charsets.UTF_8)) as Map<*, *>
            val k = m["k"] as String
            if (Crypto.hex(k).size != 32) throw JoinCodeException("This join code is damaged (the administrator key is incomplete). Scan it again or ask for a new one.")
            val addrs = (m["a"] as? List<*>).orEmpty().filterIsInstance<String>().filter { ':' in it }.take(8)
            return GroupConfig(m["g"] as String, (m["n"] as String).take(80), k, (m["an"] as? String)?.take(80) ?: "Group administrator") to addrs
        } catch (e: JoinCodeException) { throw e } catch (e: Exception) { throw JoinCodeException("This join code could not be read. Scan it again, or copy the whole code including NEXUS1:") }
    }
}
