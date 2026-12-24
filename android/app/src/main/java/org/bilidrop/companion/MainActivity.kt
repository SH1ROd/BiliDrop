package org.bilidrop.companion

import android.Manifest
import android.animation.ObjectAnimator
import android.animation.ValueAnimator
import android.content.ClipboardManager
import android.content.Context
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.Editable
import android.text.TextWatcher
import android.view.HapticFeedbackConstants
import android.view.View
import android.view.animation.DecelerateInterpolator
import android.view.animation.OvershootInterpolator
import android.widget.EditText
import android.widget.ImageButton
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.app.AppCompatDelegate
import androidx.appcompat.widget.SwitchCompat
import androidx.core.content.ContextCompat
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

class MainActivity : AppCompatActivity() {

    private lateinit var prefs: AppPrefs
    private val mainHandler = Handler(Looper.getMainLooper())
    private val bgExecutor = Executors.newSingleThreadExecutor()
    private var pollScheduler: ScheduledExecutorService? = null

    private lateinit var btnTheme: ImageButton
    private lateinit var btnPrefs: ImageButton
    private lateinit var lensCore: View
    private lateinit var tvMachineStatus: TextView
    private lateinit var tvMemberChip: TextView

    private lateinit var panelUnbound: View
    private lateinit var etConfigLink: EditText
    private lateinit var btnPasteConfig: View
    private lateinit var tvBindErr: TextView
    private lateinit var btnBind: TextView

    private lateinit var panelReady: View
    private lateinit var etVideoLink: EditText
    private lateinit var tvDetect: TextView
    private lateinit var btnPasteVideo: View
    private lateinit var tvSubmitErr: TextView
    private lateinit var tvDestEmail: TextView
    private lateinit var btnShutter: ImageButton

    private lateinit var receiptChute: View
    private lateinit var receiptCard: View
    private lateinit var tvRcptTitle: TextView
    private lateinit var tvRcptPct: TextView
    private lateinit var tvRcptStamp: TextView
    private lateinit var rcptProgressBar: ClippedShimmerProgressBar
    private lateinit var tvRcptStage: TextView
    private lateinit var tvRcptEta: TextView
    private lateinit var phaseViews: List<TextView>

    private lateinit var prefsOverlay: View
    private lateinit var prefsSheet: View
    private lateinit var tvSheetHost: TextView
    private lateinit var swSilentSlip: SwitchCompat
    private lateinit var swNotifProgress: SwitchCompat
    private lateinit var tvNotifSub: TextView
    private lateinit var tvSheetMember: TextView
    private lateinit var btnUnbind: View

    private var lensAnimator: ObjectAnimator? = null
    private var activeTaskId: String = ""
    private var receiptEjected = false
    private var stampShown = false

    private val notifPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            prefs.notifProgressEnabled = true
            syncPrefSheetState()
        } else {
            prefs.notifProgressEnabled = false
            swNotifProgress.isChecked = false
            syncPrefSheetState()
            Toast.makeText(this, "未授予通知权限，通知栏进度保持关闭", Toast.LENGTH_SHORT).show()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        prefs = AppPrefs(this)
        applySavedNightMode(recreateIfChanged = false)
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        bindViews()
        setupListeners()
        startLensBreathing()
        syncUiState()

        if (prefs.isBound && prefs.lastTaskId.isNotBlank()) {
            resumeTaskIfActive(prefs.lastTaskId)
        }
    }

    override fun onDestroy() {
        stopPolling()
        lensAnimator?.cancel()
        bgExecutor.shutdownNow()
        super.onDestroy()
    }

    private fun bindViews() {
        btnTheme = findViewById(R.id.btnTheme)
        btnPrefs = findViewById(R.id.btnPrefs)
        lensCore = findViewById(R.id.lensCore)
        tvMachineStatus = findViewById(R.id.tvMachineStatus)
        tvMemberChip = findViewById(R.id.tvMemberChip)

        panelUnbound = findViewById(R.id.panelUnbound)
        etConfigLink = findViewById(R.id.etConfigLink)
        btnPasteConfig = findViewById(R.id.btnPasteConfig)
        tvBindErr = findViewById(R.id.tvBindErr)
        btnBind = findViewById(R.id.btnBind)

        panelReady = findViewById(R.id.panelReady)
        etVideoLink = findViewById(R.id.etVideoLink)
        tvDetect = findViewById(R.id.tvDetect)
        btnPasteVideo = findViewById(R.id.btnPasteVideo)
        tvSubmitErr = findViewById(R.id.tvSubmitErr)
        tvDestEmail = findViewById(R.id.tvDestEmail)
        btnShutter = findViewById(R.id.btnShutter)

        receiptChute = findViewById(R.id.receiptChute)
        receiptCard = findViewById(R.id.receiptCard)
        tvRcptTitle = findViewById(R.id.tvRcptTitle)
        tvRcptPct = findViewById(R.id.tvRcptPct)
        tvRcptStamp = findViewById(R.id.tvRcptStamp)
        rcptProgressBar = findViewById(R.id.rcptProgressBar)
        tvRcptStage = findViewById(R.id.tvRcptStage)
        tvRcptEta = findViewById(R.id.tvRcptEta)
        phaseViews = listOf(
            findViewById(R.id.tvPh0),
            findViewById(R.id.tvPh1),
            findViewById(R.id.tvPh2),
            findViewById(R.id.tvPh3),
        )

        prefsOverlay = findViewById(R.id.prefsOverlay)
        prefsSheet = findViewById(R.id.prefsSheet)
        tvSheetHost = findViewById(R.id.tvSheetHost)
        swSilentSlip = findViewById(R.id.swSilentSlip)
        swNotifProgress = findViewById(R.id.swNotifProgress)
        tvNotifSub = findViewById(R.id.tvNotifSub)
        tvSheetMember = findViewById(R.id.tvSheetMember)
        btnUnbind = findViewById(R.id.btnUnbind)
    }

    private fun setupListeners() {
        btnTheme.setOnClickListener {
            val currentlyDark = isNightModeActive()
            prefs.themeMode = if (currentlyDark) "light" else "dark"
            applySavedNightMode(recreateIfChanged = true)
        }

        btnPrefs.setOnClickListener { openPrefsSheet() }
        prefsOverlay.setOnClickListener { closePrefsSheet() }

        btnPasteConfig.setOnClickListener {
            val clip = readClipboardText()
            if (clip.isBlank()) {
                Toast.makeText(this, "剪贴板为空", Toast.LENGTH_SHORT).show()
            } else {
                etConfigLink.setText(clip)
                etConfigLink.setSelection(clip.length)
                tvBindErr.visibility = View.GONE
            }
        }

        btnBind.setOnClickListener { handleBind() }

        btnPasteVideo.setOnClickListener {
            val clip = readClipboardText()
            if (clip.isBlank()) {
                Toast.makeText(this, "剪贴板为空", Toast.LENGTH_SHORT).show()
            } else {
                etVideoLink.setText(clip)
                etVideoLink.setSelection(clip.length)
                tvSubmitErr.visibility = View.GONE
            }
        }

        etVideoLink.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = Unit
            override fun afterTextChanged(s: Editable?) {
                val txt = s?.toString().orEmpty()
                val bv = Regex("BV[0-9A-Za-z]{10}", RegexOption.IGNORE_CASE).find(txt)?.value
                val hasShort = txt.contains("b23.tv", ignoreCase = true) || txt.contains("bilibili.com", ignoreCase = true)
                when {
                    bv != null -> {
                        tvDetect.text = "已识别 $bv"
                        tvDetect.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.accent))
                    }
                    hasShort -> {
                        tvDetect.text = "已识别 B 站链接"
                        tvDetect.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.accent))
                    }
                    else -> {
                        tvDetect.text = "b23.tv / BV"
                        tvDetect.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.muted))
                    }
                }
            }
        })

        btnShutter.setOnClickListener {
            btnShutter.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP)
            btnShutter.animate().scaleX(0.92f).scaleY(0.92f).setDuration(110).withEndAction {
                btnShutter.animate().scaleX(1f).scaleY(1f).setDuration(180)
                    .setInterpolator(OvershootInterpolator(2.2f)).start()
            }.start()
            handleManualSubmit()
        }

        swSilentSlip.setOnCheckedChangeListener { _, isChecked ->
            prefs.silentSlipEnabled = isChecked
        }

        swNotifProgress.setOnCheckedChangeListener { _, isChecked ->
            if (!isChecked) {
                prefs.notifProgressEnabled = false
                syncPrefSheetState()
                return@setOnCheckedChangeListener
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
            ) {
                notifPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            } else {
                prefs.notifProgressEnabled = true
                syncPrefSheetState()
            }
        }

        btnUnbind.setOnClickListener {
            stopPolling()
            prefs.clearBinding()
            activeTaskId = ""
            receiptEjected = false
            receiptChute.visibility = View.GONE
            etConfigLink.setText("")
            etVideoLink.setText("")
            closePrefsSheet()
            syncUiState()
        }
    }

    private fun handleBind() {
        val raw = etConfigLink.text.toString().trim()
        val parsed = ApiClient.parseConfigLink(raw)
        if (parsed == null) {
            tvBindErr.text = "请粘贴管理员提供的完整绑定链接（/share#token=...）"
            tvBindErr.visibility = View.VISIBLE
            return
        }
        when (ApiClient.classifyServerUrl(parsed.serverUrl)) {
            TransportPolicy.HTTPS -> executeBind(parsed)
            TransportPolicy.PRIVATE_LAN_HTTP -> {
                AlertDialog.Builder(this)
                    .setTitle("确认使用局域网 HTTP 连接")
                    .setMessage(
                        "目标地址为局域网明文 HTTP（${parsed.serverUrl}），传输凭据未经过 TLS 加密。\n\n" +
                            "仅建议在可信的家庭局域网内使用；如通过公网访问，请务必配置 HTTPS。是否确认继续绑定？",
                    )
                    .setNegativeButton("取消", null)
                    .setPositiveButton("确认继续") { _, _ -> executeBind(parsed) }
                    .show()
            }
            TransportPolicy.REJECTED_PUBLIC_HTTP -> {
                tvBindErr.text = "安全限制：公网地址仅支持 https://，请改用 HTTPS 地址后重新绑定"
                tvBindErr.visibility = View.VISIBLE
            }
            TransportPolicy.INVALID -> {
                tvBindErr.text = "服务端地址格式无效，请检查绑定链接"
                tvBindErr.visibility = View.VISIBLE
            }
        }
    }

    private fun executeBind(parsed: ParsedConfigLink) {
        tvBindErr.visibility = View.GONE
        btnBind.isEnabled = false
        btnBind.text = "正在校验…"

        bgExecutor.execute {
            try {
                val profile = ApiClient.verifyMember(parsed.serverUrl, parsed.token)
                prefs.saveBinding(parsed.serverUrl, parsed.token, profile.name, profile.email)
                mainHandler.post {
                    btnBind.isEnabled = true
                    btnBind.text = "验证并绑定"
                    syncUiState()
                    Toast.makeText(this, "已绑定 ${profile.name}", Toast.LENGTH_SHORT).show()
                }
            } catch (e: Exception) {
                mainHandler.post {
                    btnBind.isEnabled = true
                    btnBind.text = "验证并绑定"
                    tvBindErr.text = e.message ?: "无法连接服务端，请检查网络或配置链接"
                    tvBindErr.visibility = View.VISIBLE
                }
            }
        }
    }

    private fun handleManualSubmit() {
        if (!prefs.isBound) return
        val text = etVideoLink.text.toString().trim()
        if (text.isEmpty()) {
            tvSubmitErr.text = "请先粘贴 B 站视频链接或分享文案"
            tvSubmitErr.visibility = View.VISIBLE
            return
        }
        tvSubmitErr.visibility = View.GONE
        btnShutter.isEnabled = false

        bgExecutor.execute {
            try {
                val res = ApiClient.submitShareText(prefs.serverUrl, prefs.memberToken, text)
                prefs.lastTaskId = res.taskId
                ProgressNotificationService.startIfEnabled(this, res.taskId, text.take(40))
                mainHandler.post {
                    btnShutter.isEnabled = true
                    activeTaskId = res.taskId
                    ejectReceiptInitial(text.take(48))
                    startPolling(res.taskId)
                }
            } catch (e: Exception) {
                mainHandler.post {
                    btnShutter.isEnabled = true
                    tvSubmitErr.text = e.message ?: "投递失败，请检查网络连接"
                    tvSubmitErr.visibility = View.VISIBLE
                }
            }
        }
    }

    private fun ejectReceiptInitial(titleHint: String) {
        stampShown = false
        tvRcptTitle.text = titleHint.ifBlank { "正在解析视频…" }
        tvRcptPct.visibility = View.VISIBLE
        tvRcptPct.text = "8%"
        tvRcptStamp.visibility = View.GONE
        tvRcptStage.text = "已接单排队中"
        tvRcptEta.text = "约 2 分钟"
        rcptProgressBar.setProgressSmooth(8, isAlive = true)
        updatePhases(0, doneAll = false)

        if (!receiptEjected) {
            receiptEjected = true
            receiptChute.visibility = View.VISIBLE
            receiptCard.post {
                receiptCard.translationY = -receiptCard.height.toFloat().coerceAtLeast(220f)
                receiptCard.alpha = 0.2f
                receiptCard.animate()
                    .translationY(0f)
                    .alpha(1f)
                    .setDuration(620L)
                    .setInterpolator(OvershootInterpolator(1.1f))
                    .start()
            }
        }
    }

    private fun resumeTaskIfActive(taskId: String) {
        bgExecutor.execute {
            try {
                val st = ApiClient.fetchTaskStatus(prefs.serverUrl, prefs.memberToken, taskId)
                if (st.status != "done" && st.status != "failed") {
                    mainHandler.post {
                        activeTaskId = taskId
                        ejectReceiptInitial(st.title)
                        renderTaskProgress(st)
                        startPolling(taskId)
                    }
                }
            } catch (_: Exception) {
            }
        }
    }

    private fun startPolling(taskId: String) {
        stopPolling()
        pollScheduler = Executors.newSingleThreadScheduledExecutor().also { exec ->
            exec.scheduleWithFixedDelay(
                {
                    try {
                        val st = ApiClient.fetchTaskStatus(prefs.serverUrl, prefs.memberToken, taskId)
                        mainHandler.post { renderTaskProgress(st) }
                        if (st.status == "done" || st.status == "failed") {
                            stopPolling()
                        }
                    } catch (_: Exception) {
                    }
                },
                1500L,
                2500L,
                TimeUnit.MILLISECONDS,
            )
        }
    }

    private fun stopPolling() {
        pollScheduler?.shutdownNow()
        pollScheduler = null
    }

    private fun renderTaskProgress(st: TaskProgressState) {
        if (st.title.isNotBlank()) tvRcptTitle.text = st.title
        when (st.status) {
            "done" -> {
                rcptProgressBar.setProgressSmooth(
                    100,
                    isAlive = false,
                    finishedColorRes = if (st.cacheHit) R.color.gold else R.color.done_ink,
                )
                tvRcptStage.text = if (st.cacheHit) "共享缓存命中 · 已秒发" else "已送达 ${prefs.memberEmail}"
                tvRcptEta.text = if (st.elapsedSeconds > 0) "${st.elapsedSeconds}s" else "刚刚"
                updatePhases(3, doneAll = true)
                slamStamp(
                    label = if (st.cacheHit) "缓存秒发" else "已送达",
                    colorRes = if (st.cacheHit) R.color.gold else R.color.done_ink,
                )
            }
            "failed" -> {
                rcptProgressBar.setProgressSmooth(100, isAlive = false, finishedColorRes = R.color.err)
                tvRcptStage.text = st.errorMessage.ifBlank { "处理未完成" }
                tvRcptEta.text = ""
                updatePhases(0, doneAll = false)
                slamStamp("已拒收", R.color.err)
            }
            else -> {
                tvRcptPct.visibility = View.VISIBLE
                tvRcptPct.text = "${st.progressPct}%"
                tvRcptStamp.visibility = View.GONE
                rcptProgressBar.setProgressSmooth(st.progressPct.coerceIn(6, 96), isAlive = true)
                tvRcptStage.text = st.stageLabel.ifBlank { "处理中" }
                tvRcptEta.text = formatEta(st.etaSeconds)
                updatePhases(st.phaseIndex.coerceIn(0, 3), doneAll = false)
            }
        }
    }

    private fun slamStamp(label: String, colorRes: Int) {
        tvRcptPct.visibility = View.GONE
        tvRcptStamp.text = label
        tvRcptStamp.setTextColor(ContextCompat.getColor(this, colorRes))
        tvRcptStamp.visibility = View.VISIBLE
        if (!stampShown) {
            stampShown = true
            tvRcptStamp.scaleX = 2.0f
            tvRcptStamp.scaleY = 2.0f
            tvRcptStamp.alpha = 0f
            tvRcptStamp.animate()
                .scaleX(1f).scaleY(1f).alpha(1f)
                .setDuration(360L)
                .setInterpolator(OvershootInterpolator(1.8f))
                .start()
        }
    }

    private fun updatePhases(activeIdx: Int, doneAll: Boolean) {
        val cAccent = ContextCompat.getColor(this, R.color.accent)
        val cInk = ContextCompat.getColor(this, R.color.ink)
        val cMuted = ContextCompat.getColor(this, R.color.muted)
        phaseViews.forEachIndexed { i, tv ->
            tv.setTextColor(
                when {
                    doneAll || i < activeIdx -> cInk
                    i == activeIdx -> cAccent
                    else -> cMuted
                },
            )
        }
    }

    private fun openPrefsSheet() {
        syncPrefSheetState()
        prefsOverlay.visibility = View.VISIBLE
        prefsOverlay.alpha = 0f
        prefsOverlay.animate().alpha(1f).setDuration(220L).start()
        prefsSheet.post {
            prefsSheet.translationY = prefsSheet.height.toFloat().coerceAtLeast(300f)
            prefsSheet.animate()
                .translationY(0f)
                .setDuration(320L)
                .setInterpolator(DecelerateInterpolator(2.0f))
                .start()
        }
    }

    private fun closePrefsSheet() {
        prefsSheet.animate()
            .translationY(prefsSheet.height.toFloat().coerceAtLeast(300f))
            .setDuration(220L)
            .start()
        prefsOverlay.animate()
            .alpha(0f)
            .setDuration(220L)
            .withEndAction { prefsOverlay.visibility = View.GONE }
            .start()
    }

    private fun syncUiState() {
        btnTheme.setImageResource(if (isNightModeActive()) R.drawable.ic_sun else R.drawable.ic_moon)
        if (prefs.isBound) {
            panelUnbound.visibility = View.GONE
            panelReady.visibility = View.VISIBLE
            tvMachineStatus.text = "服务已连接"
            tvMemberChip.text = prefs.memberName.ifBlank { "已绑定" }
            tvMemberChip.setTextColor(ContextCompat.getColor(this, R.color.ink_2))
            tvDestEmail.text = prefs.memberEmail.ifBlank { "已绑定收件邮箱" }
        } else {
            panelUnbound.visibility = View.VISIBLE
            panelReady.visibility = View.GONE
            tvMachineStatus.text = "等待绑定"
            tvMemberChip.text = "未绑定"
            tvMemberChip.setTextColor(ContextCompat.getColor(this, R.color.warn))
        }
        syncPrefSheetState()
    }

    private fun syncPrefSheetState() {
        swSilentSlip.isChecked = prefs.silentSlipEnabled
        swNotifProgress.isChecked = prefs.notifProgressEnabled
        tvNotifSub.text = if (prefs.notifProgressEnabled) "已开启 · 后台实时轮询进度" else "默认关闭 · 按需开启"
        tvNotifSub.setTextColor(
            ContextCompat.getColor(this, if (prefs.notifProgressEnabled) R.color.accent else R.color.muted),
        )
        tvSheetHost.text = prefs.serverUrl.removePrefix("https://").removePrefix("http://")
        tvSheetMember.text = if (prefs.isBound) "当前成员：${prefs.memberName}" else "尚未绑定成员"
        btnUnbind.visibility = if (prefs.isBound) View.VISIBLE else View.GONE
    }

    private fun startLensBreathing() {
        lensAnimator?.cancel()
        lensAnimator = ObjectAnimator.ofFloat(lensCore, View.ALPHA, 1f, 0.35f).apply {
            duration = 1200L
            repeatCount = ValueAnimator.INFINITE
            repeatMode = ValueAnimator.REVERSE
            start()
        }
    }

    private fun applySavedNightMode(recreateIfChanged: Boolean) {
        val target = when (prefs.themeMode) {
            "light" -> AppCompatDelegate.MODE_NIGHT_NO
            "dark" -> AppCompatDelegate.MODE_NIGHT_YES
            else -> AppCompatDelegate.MODE_NIGHT_FOLLOW_SYSTEM
        }
        if (AppCompatDelegate.getDefaultNightMode() != target) {
            AppCompatDelegate.setDefaultNightMode(target)
            if (recreateIfChanged) recreate()
        }
    }

    private fun isNightModeActive(): Boolean {
        val uiMode = resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK
        return uiMode == Configuration.UI_MODE_NIGHT_YES
    }

    private fun readClipboardText(): String {
        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        val item = cm.primaryClip?.getItemAt(0) ?: return ""
        return item.coerceToText(this)?.toString()?.trim().orEmpty()
    }

    private fun formatEta(sec: Int): String {
        if (sec <= 5) return "即将完成"
        if (sec < 60) return "约 $sec 秒"
        return "约 ${sec / 60} 分 ${sec % 60} 秒"
    }
}
