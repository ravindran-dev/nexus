package org.nexus.core

import org.bouncycastle.crypto.agreement.X25519Agreement
import org.bouncycastle.crypto.digests.SHA256Digest
import org.bouncycastle.crypto.generators.HKDFBytesGenerator
import org.bouncycastle.crypto.modes.ChaCha20Poly1305
import org.bouncycastle.crypto.params.AEADParameters
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters
import org.bouncycastle.crypto.params.Ed25519PublicKeyParameters
import org.bouncycastle.crypto.params.HKDFParameters
import org.bouncycastle.crypto.params.KeyParameter
import org.bouncycastle.crypto.params.X25519PrivateKeyParameters
import org.bouncycastle.crypto.params.X25519PublicKeyParameters
import org.bouncycastle.crypto.signers.Ed25519Signer
import java.security.MessageDigest
import java.security.SecureRandom

/** Primitives via the BouncyCastle lightweight API, so they behave identically on every Android version. */
object Crypto {
    val random = SecureRandom()

    fun hex(s: String): ByteArray {
        require(s.length % 2 == 0) { "odd hex length" }
        return ByteArray(s.length / 2) { s.substring(it * 2, it * 2 + 2).toInt(16).toByte() }
    }
    fun ByteArray.toHex(): String {
        val d = "0123456789abcdef"; val sb = StringBuilder(size * 2)
        for (b in this) { sb.append(d[(b.toInt() shr 4) and 15]); sb.append(d[b.toInt() and 15]) }
        return sb.toString()
    }
    fun sha256(b: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(b)
    fun randomBytes(n: Int) = ByteArray(n).also { random.nextBytes(it) }

    fun ed25519Public(seed: ByteArray): ByteArray = Ed25519PrivateKeyParameters(seed, 0).generatePublicKey().encoded

    fun sign(seed: ByteArray, msg: ByteArray): ByteArray = Ed25519Signer().run {
        init(true, Ed25519PrivateKeyParameters(seed, 0)); update(msg, 0, msg.size); generateSignature()
    }

    fun verify(pubHex: String, msg: ByteArray, sigHex: String): Boolean = try {
        val pub = hex(pubHex); val sig = hex(sigHex)
        pub.size == 32 && sig.size == 64 && Ed25519Signer().run {
            init(false, Ed25519PublicKeyParameters(pub, 0)); update(msg, 0, msg.size); verifySignature(sig)
        }
    } catch (e: Exception) { false }

    class X25519Key {
        private val sk = X25519PrivateKeyParameters(random)
        val publicHex: String = sk.generatePublicKey().encoded.toHex()
        fun agree(peerPub: ByteArray): ByteArray = ByteArray(32).also {
            X25519Agreement().run { init(sk); calculateAgreement(X25519PublicKeyParameters(peerPub, 0), it, 0) }
        }
    }

    fun hkdf(ikm: ByteArray, salt: ByteArray, info: ByteArray, len: Int): ByteArray = ByteArray(len).also {
        HKDFBytesGenerator(SHA256Digest()).run { init(HKDFParameters(ikm, salt, info)); generateBytes(it, 0, len) }
    }

    /** ChaCha20-Poly1305 (RFC 8439) with a 96-bit nonce = 4 zero bytes || 64-bit big-endian counter. */
    class Aead(private val key: ByteArray) {
        private fun nonce(ctr: Long) = ByteArray(12).also { for (i in 0 until 8) it[4 + i] = (ctr ushr (56 - 8 * i)).toByte() }
        private fun run(enc: Boolean, ctr: Long, input: ByteArray): ByteArray {
            val c = ChaCha20Poly1305(); c.init(enc, AEADParameters(KeyParameter(key), 128, nonce(ctr)))
            val out = ByteArray(c.getOutputSize(input.size))
            val n = c.processBytes(input, 0, input.size, out, 0)
            val m = c.doFinal(out, n) // throws InvalidCipherTextException on a bad tag
            return if (n + m == out.size) out else out.copyOf(n + m)
        }
        fun seal(ctr: Long, pt: ByteArray) = run(true, ctr, pt)
        fun open(ctr: Long, ct: ByteArray) = run(false, ctr, ct)
    }
}
