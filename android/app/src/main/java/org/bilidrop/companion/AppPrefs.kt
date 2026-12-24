package org.bilidrop.companion

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

class AppPrefs(context: Context) {
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences("bilidrop_prefs", Context.MODE_PRIVATE)

    var serverUrl: String
        get() = (prefs.getString(KEY_SERVER_URL, "") ?: "").trim().trimEnd('/')
        set(value) = prefs.edit().putString(KEY_SERVER_URL, value.trim().trimEnd('/')).apply()

    var memberToken: String
        get() {
            val enc = prefs.getString(KEY_TOKEN_ENC, "").orEmpty().trim()
            if (enc.isNotEmpty()) {
                return decryptToken(enc).trim()
            }
            // Transparent one-time migration from legacy plaintext preference
            val legacy = prefs.getString(KEY_TOKEN_LEGACY, "").orEmpty().trim()
            if (legacy.isNotEmpty()) {
                val migrated = encryptToken(legacy)
                if (migrated != null) {
                    prefs.edit()
                        .putString(KEY_TOKEN_ENC, migrated)
                        .remove(KEY_TOKEN_LEGACY)
                        .apply()
                }
                return legacy
            }
            return ""
        }
        set(value) {
            val clean = value.trim()
            if (clean.isEmpty()) {
                prefs.edit().remove(KEY_TOKEN_ENC).remove(KEY_TOKEN_LEGACY).apply()
                return
            }
            val enc = encryptToken(clean)
            if (enc != null) {
                prefs.edit().putString(KEY_TOKEN_ENC, enc).remove(KEY_TOKEN_LEGACY).apply()
            } else {
                // Only fallback if AndroidKeyStore is unexpectedly unavailable on a broken ROM
                prefs.edit().putString(KEY_TOKEN_LEGACY, clean).remove(KEY_TOKEN_ENC).apply()
            }
        }

    var memberName: String
        get() = (prefs.getString(KEY_MEMBER_NAME, "") ?: "").trim()
        set(value) = prefs.edit().putString(KEY_MEMBER_NAME, value.trim()).apply()

    var memberEmail: String
        get() = (prefs.getString(KEY_MEMBER_EMAIL, "") ?: "").trim()
        set(value) = prefs.edit().putString(KEY_MEMBER_EMAIL, value.trim()).apply()

    /** Default ON: show minimalist floating mini-receipt slip over Bilibili without jumping away. */
    var silentSlipEnabled: Boolean
        get() = prefs.getBoolean(KEY_SILENT_SLIP, true)
        set(value) = prefs.edit().putBoolean(KEY_SILENT_SLIP, value).apply()

    /** Default OFF per user preference: opt-in notification shade progress bar with ETA. */
    var notifProgressEnabled: Boolean
        get() = prefs.getBoolean(KEY_NOTIF_PROGRESS, false)
        set(value) = prefs.edit().putBoolean(KEY_NOTIF_PROGRESS, value).apply()

    /** "system" | "light" | "dark" */
    var themeMode: String
        get() = prefs.getString(KEY_THEME_MODE, "system") ?: "system"
        set(value) = prefs.edit().putString(KEY_THEME_MODE, value).apply()

    var lastTaskId: String
        get() = prefs.getString(KEY_LAST_TASK_ID, "") ?: ""
        set(value) = prefs.edit().putString(KEY_LAST_TASK_ID, value).apply()

    val isBound: Boolean
        get() = serverUrl.isNotEmpty() && memberToken.isNotEmpty()

    fun saveBinding(url: String, token: String, name: String, email: String) {
        serverUrl = url
        memberToken = token
        prefs.edit()
            .putString(KEY_MEMBER_NAME, name.trim())
            .putString(KEY_MEMBER_EMAIL, email.trim())
            .apply()
    }

    fun clearBinding() {
        prefs.edit()
            .remove(KEY_SERVER_URL)
            .remove(KEY_TOKEN_ENC)
            .remove(KEY_TOKEN_LEGACY)
            .remove(KEY_MEMBER_NAME)
            .remove(KEY_MEMBER_EMAIL)
            .remove(KEY_LAST_TASK_ID)
            .apply()
    }

    private fun getOrCreateKey(): SecretKey {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        val existing = ks.getKey(KEYSTORE_ALIAS, null) as? SecretKey
        if (existing != null) return existing

        val keyGenerator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
        val spec = KeyGenParameterSpec.Builder(
            KEYSTORE_ALIAS,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()
        keyGenerator.init(spec)
        return keyGenerator.generateKey()
    }

    private fun encryptToken(plain: String): String? {
        return try {
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.ENCRYPT_MODE, getOrCreateKey())
            val iv = cipher.iv
            val ct = cipher.doFinal(plain.toByteArray(Charsets.UTF_8))
            val ivB64 = Base64.encodeToString(iv, Base64.NO_WRAP)
            val ctB64 = Base64.encodeToString(ct, Base64.NO_WRAP)
            "$ENC_PREFIX$ivB64:$ctB64"
        } catch (_: Exception) {
            null
        }
    }

    private fun decryptToken(stored: String): String {
        if (!stored.startsWith(ENC_PREFIX)) return ""
        return try {
            val payload = stored.removePrefix(ENC_PREFIX)
            val parts = payload.split(":", limit = 2)
            if (parts.size != 2) return ""
            val iv = Base64.decode(parts[0], Base64.NO_WRAP)
            val ct = Base64.decode(parts[1], Base64.NO_WRAP)
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, getOrCreateKey(), GCMParameterSpec(128, iv))
            String(cipher.doFinal(ct), Charsets.UTF_8)
        } catch (_: Exception) {
            ""
        }
    }

    companion object {
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"
        private const val KEYSTORE_ALIAS = "bilidrop_member_token_v1"
        private const val TRANSFORMATION = "AES/GCM/NoPadding"
        private const val ENC_PREFIX = "enc1:"

        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_TOKEN_ENC = "member_token_enc"
        private const val KEY_TOKEN_LEGACY = "member_token"
        private const val KEY_MEMBER_NAME = "member_name"
        private const val KEY_MEMBER_EMAIL = "member_email"
        private const val KEY_SILENT_SLIP = "silent_slip_enabled"
        private const val KEY_NOTIF_PROGRESS = "notif_progress_enabled"
        private const val KEY_THEME_MODE = "theme_mode"
        private const val KEY_LAST_TASK_ID = "last_task_id"
    }
}
