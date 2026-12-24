package org.bilidrop.companion

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

/**
 * Optional, default-OFF short-lived foreground service that polls /api/v1/tasks/{taskId}
 * every 3s to show live progress & ETA in the Android notification shade, then cleanly
 * stops itself as soon as the report finishes or fails (zero idle battery drain).
 */
class ProgressNotificationService : Service() {

    private var scheduler: ScheduledExecutorService? = null
    private var pollCount = 0

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val taskId = intent?.getStringExtra(EXTRA_TASK_ID).orEmpty()
        val initialTitle = intent?.getStringExtra(EXTRA_TITLE).orEmpty().ifBlank { "BiliDrop 深度研报" }
        val prefs = AppPrefs(this)
        if (taskId.isEmpty() || !prefs.isBound || !prefs.notifProgressEnabled) {
            stopSelf()
            return START_NOT_STICKY
        }

        ensureChannels()
        val initial = buildProgressNotification(
            title = "正在交由服务端处理",
            sub = initialTitle,
            pct = 8,
            etaText = "预计约 2 分钟",
        )
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIF_ID_LIVE, initial, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        } else {
            startForeground(NOTIF_ID_LIVE, initial)
        }

        scheduler?.shutdownNow()
        pollCount = 0
        scheduler = Executors.newSingleThreadScheduledExecutor().also { exec ->
            exec.scheduleWithFixedDelay(
                { pollOnce(prefs, taskId) },
                2L,
                3L,
                TimeUnit.SECONDS,
            )
        }
        return START_NOT_STICKY
    }

    private fun pollOnce(prefs: AppPrefs, taskId: String) {
        pollCount++
        if (pollCount > 240) { // 12 min safety cap
            finishService()
            return
        }
        try {
            val st = ApiClient.fetchTaskStatus(prefs.serverUrl, prefs.memberToken, taskId)
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            when (st.status) {
                "done" -> {
                    val doneTitle = if (st.cacheHit) "共享缓存命中 · 已秒发邮箱" else "深度研报已送达邮箱"
                    val doneSub = st.title.ifBlank { "已发送至 ${prefs.memberEmail}" }
                    nm.notify(NOTIF_ID_FINAL, buildFinalNotification(doneTitle, doneSub))
                    finishService()
                }
                "failed" -> {
                    val errSub = st.errorMessage.ifBlank { "处理未完成，请查看管理后台" }
                    nm.notify(NOTIF_ID_FINAL, buildFinalNotification("投递未能完成", errSub))
                    finishService()
                }
                else -> {
                    val etaTxt = formatEta(st.etaSeconds)
                    nm.notify(
                        NOTIF_ID_LIVE,
                        buildProgressNotification(
                            title = st.stageLabel.ifBlank { "处理中" },
                            sub = st.title.ifBlank { "任务 $taskId" },
                            pct = st.progressPct.coerceIn(5, 96),
                            etaText = etaTxt,
                        ),
                    )
                }
            }
        } catch (_: Exception) {
            // Transient network drop: keep retrying quietly until cap
        }
    }

    private fun finishService() {
        scheduler?.shutdownNow()
        scheduler = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        scheduler?.shutdownNow()
        scheduler = null
        super.onDestroy()
    }

    private fun ensureChannels() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val live = NotificationChannel(
            CHANNEL_LIVE,
            "研报实时进度",
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = "开启后在通知栏展示研报生成进度与预计剩余时间"
            setShowBadge(false)
        }
        val done = NotificationChannel(
            CHANNEL_DONE,
            "研报送达提醒",
            NotificationManager.IMPORTANCE_DEFAULT,
        ).apply {
            description = "深度研报送达邮箱或异常时的结果通知"
        }
        nm.createNotificationChannel(live)
        nm.createNotificationChannel(done)
    }

    private fun openAppPendingIntent(): PendingIntent {
        val intent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        return PendingIntent.getActivity(
            this,
            0,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private fun buildProgressNotification(
        title: String,
        sub: String,
        pct: Int,
        etaText: String,
    ): Notification {
        return NotificationCompat.Builder(this, CHANNEL_LIVE)
            .setSmallIcon(R.drawable.ic_dispenser)
            .setContentTitle(title)
            .setContentText(sub)
            .setSubText("$pct% · $etaText")
            .setProgress(100, pct, false)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(openAppPendingIntent())
            .build()
    }

    private fun buildFinalNotification(title: String, sub: String): Notification {
        return NotificationCompat.Builder(this, CHANNEL_DONE)
            .setSmallIcon(R.drawable.ic_dispenser)
            .setContentTitle(title)
            .setContentText(sub)
            .setAutoCancel(true)
            .setContentIntent(openAppPendingIntent())
            .build()
    }

    private fun formatEta(sec: Int): String {
        if (sec <= 5) return "即将完成"
        if (sec < 60) return "约 $sec 秒"
        return "约 ${sec / 60} 分 ${sec % 60} 秒"
    }

    companion object {
        const val EXTRA_TASK_ID = "task_id"
        const val EXTRA_TITLE = "title"
        private const val CHANNEL_LIVE = "bilidrop_live_progress"
        private const val CHANNEL_DONE = "bilidrop_done"
        private const val NOTIF_ID_LIVE = 2001
        private const val NOTIF_ID_FINAL = 2002

        fun startIfEnabled(context: Context, taskId: String, title: String) {
            val prefs = AppPrefs(context)
            if (!prefs.notifProgressEnabled || taskId.isBlank()) return
            val i = Intent(context, ProgressNotificationService::class.java).apply {
                putExtra(EXTRA_TASK_ID, taskId)
                putExtra(EXTRA_TITLE, title)
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(i)
            } else {
                context.startService(i)
            }
        }
    }
}
