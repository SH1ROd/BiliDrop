package org.bilidrop.companion

import android.net.Uri
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLDecoder

data class ParsedConfigLink(
    val serverUrl: String,
    val token: String,
)

data class MemberProfile(
    val id: Int,
    val name: String,
    val email: String,
)

data class SubmitOutcome(
    val taskId: String,
    val status: String,
    val memberName: String,
    val memberEmail: String,
    val message: String,
)

data class TaskProgressState(
    val taskId: String,
    val status: String,
    val title: String,
    val cacheHit: Boolean,
    val errorMessage: String,
    val progressPct: Int,
    val etaSeconds: Int,
    val elapsedSeconds: Int,
    val stageLabel: String,
    val phaseIndex: Int,
)

class ApiException(val statusCode: Int, message: String) : Exception(message)

enum class TransportPolicy {
    HTTPS,
    PRIVATE_LAN_HTTP,
    REJECTED_PUBLIC_HTTP,
    INVALID,
}

object ApiClient {

    val DEFAULT_SERVER_URL: String
        get() = BuildConfig.DEFAULT_SERVER_URL.trim()

    /**
     * Classifies a target server URL according to BiliDrop's transport security policy:
     *   - https://...                       -> HTTPS (allowed)
     *   - http:// + private LAN / loopback  -> PRIVATE_LAN_HTTP (requires explicit user confirmation)
     *   - http:// + public host             -> REJECTED_PUBLIC_HTTP (blocked by default)
     */
    fun classifyServerUrl(rawUrl: String): TransportPolicy {
        val uri = try {
            Uri.parse(rawUrl.trim())
        } catch (_: Exception) {
            return TransportPolicy.INVALID
        }
        val scheme = uri.scheme?.lowercase().orEmpty()
        val host = uri.host?.lowercase()?.trimEnd('.').orEmpty()
        if (host.isEmpty()) return TransportPolicy.INVALID
        return when (scheme) {
            "https" -> TransportPolicy.HTTPS
            "http" -> if (isPrivateLanHost(host)) TransportPolicy.PRIVATE_LAN_HTTP else TransportPolicy.REJECTED_PUBLIC_HTTP
            else -> TransportPolicy.INVALID
        }
    }

    private fun isPrivateLanHost(host: String): Boolean {
        if (host == "localhost" || host == "::1" || host == "[::1]") return true
        if (host.endsWith(".local") || host.endsWith(".lan") || host.endsWith(".home.arpa")) return true
        // IPv4 literal check (RFC1918, loopback 127/8, link-local 169.254/16, Tailscale/CGNAT 100.64/10)
        val ipv4 = Regex("^(\\d{1,3})\\.(\\d{1,3})\\.(\\d{1,3})\\.(\\d{1,3})$").matchEntire(host)
        if (ipv4 != null) {
            val a = ipv4.groupValues[1].toIntOrNull() ?: return false
            val b = ipv4.groupValues[2].toIntOrNull() ?: return false
            val c = ipv4.groupValues[3].toIntOrNull() ?: return false
            val d = ipv4.groupValues[4].toIntOrNull() ?: return false
            if (a !in 0..255 || b !in 0..255 || c !in 0..255 || d !in 0..255) return false
            return a == 10 ||
                a == 127 ||
                (a == 192 && b == 168) ||
                (a == 172 && b in 16..31) ||
                (a == 169 && b == 254) ||
                (a == 100 && b in 64..127)
        }
        return false
    }

    /**
     * Parses either:
     *   1) A full setup link (works in both open-source & hosted builds):
     *      https://bilidrop.example.com/share#token=bd_xxx
     *      http://192.168.1.100:8780/?token=bd_xxx
     *   2) A bare member token (when built with -PBILIDROP_DEFAULT_SERVER=...): bd_xxxxxxxx
     */
    fun parseConfigLink(raw: String): ParsedConfigLink? {
        val text = raw.trim()
        if (text.isEmpty()) return null

        // 1. Check for full URL with embedded token first
        val urlMatch = Regex("https?://[^\\s\"'<>]+", RegexOption.IGNORE_CASE).find(text)?.value
        if (urlMatch != null) {
            val uri = try {
                Uri.parse(urlMatch)
            } catch (_: Exception) {
                null
            }
            val scheme = uri?.scheme?.lowercase()
            val host = uri?.host
            if ((scheme == "http" || scheme == "https") && !host.isNullOrBlank()) {
                val portPart = if (uri.port != -1) ":${uri.port}" else ""
                val serverUrl = "$scheme://$host$portPart"
                var token = uri.getQueryParameter("token")?.trim().orEmpty()
                if (token.isEmpty()) {
                    val frag = uri.fragment.orEmpty()
                    for (part in frag.split("&")) {
                        val kv = part.split("=", limit = 2)
                        if (kv.size == 2 && kv[0].trim() == "token") {
                            token = try {
                                URLDecoder.decode(kv[1].trim(), "UTF-8")
                            } catch (_: Exception) {
                                kv[1].trim()
                            }
                            break
                        }
                    }
                }
                if (token.isNotEmpty()) {
                    return ParsedConfigLink(serverUrl = serverUrl, token = token)
                }
            }
        }

        // 2. Extract bare member token (only when build has a default server configured)
        if (DEFAULT_SERVER_URL.isNotBlank()) {
            val bdToken = Regex("bd_[A-Za-z0-9_\\-]{8,}").find(text)?.value
            if (bdToken != null) {
                return ParsedConfigLink(serverUrl = DEFAULT_SERVER_URL, token = bdToken)
            }
            val stripped = text.removePrefix("Bearer ").removePrefix("bearer ").trim()
            if (stripped.length >= 12 && !stripped.contains(" ") && !stripped.contains("\n")) {
                return ParsedConfigLink(serverUrl = DEFAULT_SERVER_URL, token = stripped)
            }
        }
        return null
    }

    fun verifyMember(serverUrl: String, token: String): MemberProfile {
        val obj = requestJson(
            method = "GET",
            urlStr = "${serverUrl.trimEnd('/')}/api/v1/me",
            token = token,
            body = null,
            timeoutMs = 10_000,
        )
        return MemberProfile(
            id = obj.optInt("id", 0),
            name = obj.optString("name", "成员"),
            email = obj.optString("email", ""),
        )
    }

    fun submitShareText(
        serverUrl: String,
        token: String,
        text: String,
        forceRefresh: Boolean = false,
    ): SubmitOutcome {
        val payload = JSONObject()
            .put("text", text.trim())
            .put("force_refresh", forceRefresh)
        val obj = requestJson(
            method = "POST",
            urlStr = "${serverUrl.trimEnd('/')}/api/v1/submit",
            token = token,
            body = payload.toString(),
            timeoutMs = 12_000,
        )
        return SubmitOutcome(
            taskId = obj.optString("task_id", ""),
            status = obj.optString("status", "queued"),
            memberName = obj.optString("member_name", ""),
            memberEmail = obj.optString("member_email", ""),
            message = obj.optString("message", "已投递给服务端"),
        )
    }

    fun fetchTaskStatus(serverUrl: String, token: String, taskId: String): TaskProgressState {
        val obj = requestJson(
            method = "GET",
            urlStr = "${serverUrl.trimEnd('/')}/api/v1/tasks/$taskId",
            token = token,
            body = null,
            timeoutMs = 10_000,
        )
        return TaskProgressState(
            taskId = obj.optString("task_id", taskId),
            status = obj.optString("status", "queued"),
            title = obj.optString("title", ""),
            cacheHit = obj.optBoolean("cache_hit", false),
            errorMessage = obj.optString("error_message", ""),
            progressPct = obj.optInt("progress_pct", 10),
            etaSeconds = obj.optInt("eta_seconds", 0),
            elapsedSeconds = obj.optInt("elapsed_seconds", 0),
            stageLabel = obj.optString("stage_label", "处理中"),
            phaseIndex = obj.optInt("phase_index", 0),
        )
    }

    private fun requestJson(
        method: String,
        urlStr: String,
        token: String,
        body: String?,
        timeoutMs: Int,
    ): JSONObject {
        when (classifyServerUrl(urlStr)) {
            TransportPolicy.REJECTED_PUBLIC_HTTP ->
                throw ApiException(0, "安全限制：公网服务必须使用 https://，请更换 HTTPS 地址后重试")
            TransportPolicy.INVALID ->
                throw ApiException(0, "服务端地址格式无效，请检查配置链接")
            else -> Unit
        }
        val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
            requestMethod = method
            connectTimeout = timeoutMs
            readTimeout = timeoutMs
            setRequestProperty("Accept", "application/json")
            setRequestProperty("Authorization", "Bearer $token")
            if (body != null) {
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
            }
        }
        try {
            if (body != null) {
                OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use { it.write(body) }
            }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else (conn.errorStream ?: conn.inputStream)
            val raw = stream?.use { BufferedReader(InputStreamReader(it, Charsets.UTF_8)).readText() }.orEmpty()
            val json = try {
                if (raw.isNotBlank()) JSONObject(raw) else JSONObject()
            } catch (_: Exception) {
                JSONObject()
            }
            if (code !in 200..299) {
                val detail = json.optString("detail").ifBlank { "请求失败 (HTTP $code)" }
                throw ApiException(code, detail)
            }
            return json
        } finally {
            conn.disconnect()
        }
    }
}
