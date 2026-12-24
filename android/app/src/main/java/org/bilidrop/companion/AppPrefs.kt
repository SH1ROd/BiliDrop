package org.bilidrop.companion

import android.content.Context
import android.content.SharedPreferences

class AppPrefs(context: Context) {
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences("bilidrop_prefs", Context.MODE_PRIVATE)

    var serverUrl: String
        get() = (prefs.getString(KEY_SERVER_URL, "") ?: "").trim().trimEnd('/')
        set(value) = prefs.edit().putString(KEY_SERVER_URL, value.trim().trimEnd('/')).apply()

    var memberToken: String
        get() = (prefs.getString(KEY_TOKEN, "") ?: "").trim()
        set(value) = prefs.edit().putString(KEY_TOKEN, value.trim()).apply()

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
        prefs.edit()
            .putString(KEY_SERVER_URL, url.trim().trimEnd('/'))
            .putString(KEY_TOKEN, token.trim())
            .putString(KEY_MEMBER_NAME, name.trim())
            .putString(KEY_MEMBER_EMAIL, email.trim())
            .apply()
    }

    fun clearBinding() {
        prefs.edit()
            .remove(KEY_SERVER_URL)
            .remove(KEY_TOKEN)
            .remove(KEY_MEMBER_NAME)
            .remove(KEY_MEMBER_EMAIL)
            .remove(KEY_LAST_TASK_ID)
            .apply()
    }

    companion object {
        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_TOKEN = "member_token"
        private const val KEY_MEMBER_NAME = "member_name"
        private const val KEY_MEMBER_EMAIL = "member_email"
        private const val KEY_SILENT_SLIP = "silent_slip_enabled"
        private const val KEY_NOTIF_PROGRESS = "notif_progress_enabled"
        private const val KEY_THEME_MODE = "theme_mode"
        private const val KEY_LAST_TASK_ID = "last_task_id"
    }
}
