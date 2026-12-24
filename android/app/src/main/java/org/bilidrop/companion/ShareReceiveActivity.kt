package org.bilidrop.companion

import android.animation.ObjectAnimator
import android.animation.ValueAnimator
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.HapticFeedbackConstants
import android.view.View
import android.view.WindowManager
import android.view.animation.DecelerateInterpolator
import android.view.animation.LinearInterpolator
import android.view.animation.OvershootInterpolator
import android.widget.ImageView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import java.util.concurrent.Executors

/**
 * Transparent non-intrusive share target for Android's ACTION_SEND menu.
 * Keeps the user right inside Bilibili without switching screens, sliding up a
 * compact miniature receipt slip at the bottom that morphs to a stamped confirmation
 * and auto-dismisses smoothly after ~2.2 seconds.
 */
class ShareReceiveActivity : AppCompatActivity() {

    private lateinit var prefs: AppPrefs
    private val mainHandler = Handler(Looper.getMainLooper())
    private val bgExecutor = Executors.newSingleThreadExecutor()

    private lateinit var miniSlipContainer: View
    private lateinit var ivMiniIcon: ImageView
    private lateinit var tvMiniTitle: TextView
    private lateinit var tvMiniSub: TextView
    private lateinit var tvMiniStamp: TextView
    private lateinit var btnMiniAction: TextView

    private var spinAnim: ObjectAnimator? = null
    private var dismissScheduled = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = AppPrefs(this)

        // Allow touches outside the slip to stay non-blocking & keep Bilibili visible
        window.addFlags(WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL)

        val sharedText = extractSharedText(intent)
        if (sharedText.isBlank()) {
            finish()
            return
        }

        // If user explicitly turned off floating slip, submit silently + quick toast
        if (!prefs.silentSlipEnabled && prefs.isBound) {
            submitHeadless(sharedText)
            return
        }

        setContentView(R.layout.activity_share_overlay)
        miniSlipContainer = findViewById(R.id.miniSlipContainer)
        ivMiniIcon = findViewById(R.id.ivMiniIcon)
        tvMiniTitle = findViewById(R.id.tvMiniTitle)
        tvMiniSub = findViewById(R.id.tvMiniSub)
        tvMiniStamp = findViewById(R.id.tvMiniStamp)
        btnMiniAction = findViewById(R.id.btnMiniAction)

        findViewById<View>(R.id.overlayRoot).setOnClickListener { dismissAndFinish() }

        slideInSlip()

        if (!prefs.isBound) {
            showUnboundState()
            return
        }

        showSubmittingState(sharedText)
        bgExecutor.execute {
            try {
                val res = ApiClient.submitShareText(prefs.serverUrl, prefs.memberToken, sharedText)
                prefs.lastTaskId = res.taskId
                ProgressNotificationService.startIfEnabled(this, res.taskId, sharedText.take(40))
                mainHandler.post {
                    showAcceptedState(res)
                }
            } catch (e: ApiException) {
                mainHandler.post {
                    if (e.statusCode == 401) {
                        showErrorState("Token 已失效", "请打开 BiliDrop 重新绑定", showBindAction = true)
                    } else {
                        showErrorState("暂不支持此链接", e.message ?: "请分享 B 站投稿视频", showBindAction = false)
                    }
                }
            } catch (_: Exception) {
                mainHandler.post {
                    showErrorState("暂时无法连接服务端", "请检查网络后重新分享", showBindAction = false)
                }
            }
        }
    }

    private fun submitHeadless(sharedText: String) {
        bgExecutor.execute {
            try {
                val res = ApiClient.submitShareText(prefs.serverUrl, prefs.memberToken, sharedText)
                prefs.lastTaskId = res.taskId
                ProgressNotificationService.startIfEnabled(this, res.taskId, sharedText.take(40))
                mainHandler.post {
                    Toast.makeText(applicationContext, "BiliDrop 已接单，完成后发至邮箱", Toast.LENGTH_SHORT).show()
                    finish()
                }
            } catch (e: Exception) {
                mainHandler.post {
                    Toast.makeText(applicationContext, e.message ?: "BiliDrop 投递失败", Toast.LENGTH_SHORT).show()
                    finish()
                }
            }
        }
    }

    private fun slideInSlip() {
        miniSlipContainer.translationY = 260f
        miniSlipContainer.alpha = 0f
        miniSlipContainer.animate()
            .translationY(0f)
            .alpha(1f)
            .setDuration(320L)
            .setInterpolator(OvershootInterpolator(1.05f))
            .start()
    }

    private fun showSubmittingState(sharedText: String) {
        val bv = Regex("BV[0-9A-Za-z]{10}", RegexOption.IGNORE_CASE).find(sharedText)?.value
        tvMiniTitle.text = "正在投递至 BiliDrop"
        tvMiniSub.text = bv ?: "移交服务端处理…"
        ivMiniIcon.setImageResource(R.drawable.ic_running)
        ivMiniIcon.setColorFilter(ContextCompat.getColor(this, R.color.accent))
        spinAnim = ObjectAnimator.ofFloat(ivMiniIcon, View.ROTATION, 0f, 360f).apply {
            duration = 1600L
            repeatCount = ValueAnimator.INFINITE
            interpolator = LinearInterpolator()
            start()
        }
    }

    private fun showAcceptedState(res: SubmitOutcome) {
        spinAnim?.cancel()
        ivMiniIcon.rotation = 0f
        ivMiniIcon.setImageResource(R.drawable.ic_dispenser)
        ivMiniIcon.setColorFilter(ContextCompat.getColor(this, R.color.accent))
        tvMiniTitle.text = "已接单 · 研报将发至邮箱"
        tvMiniSub.text = res.memberEmail.ifBlank { prefs.memberEmail }

        miniSlipContainer.performHapticFeedback(HapticFeedbackConstants.CONFIRM)
        tvMiniStamp.text = "已接单"
        tvMiniStamp.visibility = View.VISIBLE
        tvMiniStamp.scaleX = 1.9f
        tvMiniStamp.scaleY = 1.9f
        tvMiniStamp.alpha = 0f
        tvMiniStamp.animate()
            .scaleX(1f).scaleY(1f).alpha(1f)
            .setDuration(320L)
            .setInterpolator(OvershootInterpolator(1.8f))
            .start()

        scheduleDismiss(2200L)
    }

    private fun showUnboundState() {
        ivMiniIcon.setImageResource(R.drawable.ic_warn)
        ivMiniIcon.setColorFilter(ContextCompat.getColor(this, R.color.warn))
        tvMiniTitle.text = "吐纸机尚未绑定"
        tvMiniSub.text = "打开 BiliDrop 粘贴专属 Token 即可"
        btnMiniAction.text = "去绑定"
        btnMiniAction.visibility = View.VISIBLE
        btnMiniAction.setOnClickListener {
            startActivity(Intent(this, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
            })
            finish()
        }
        scheduleDismiss(4200L)
    }

    private fun showErrorState(title: String, sub: String, showBindAction: Boolean) {
        spinAnim?.cancel()
        ivMiniIcon.rotation = 0f
        ivMiniIcon.setImageResource(if (showBindAction) R.drawable.ic_warn else R.drawable.ic_failed)
        ivMiniIcon.setColorFilter(
            ContextCompat.getColor(this, if (showBindAction) R.color.warn else R.color.err),
        )
        tvMiniTitle.text = title
        tvMiniSub.text = sub
        if (showBindAction) {
            btnMiniAction.text = "去绑定"
            btnMiniAction.visibility = View.VISIBLE
            btnMiniAction.setOnClickListener {
                startActivity(Intent(this, MainActivity::class.java).apply {
                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
                })
                finish()
            }
        }
        scheduleDismiss(3200L)
    }

    private fun scheduleDismiss(delayMs: Long) {
        if (dismissScheduled) return
        dismissScheduled = true
        mainHandler.postDelayed({ dismissAndFinish() }, delayMs)
    }

    private fun dismissAndFinish() {
        if (isFinishing) return
        miniSlipContainer.animate()
            .translationY(260f)
            .alpha(0f)
            .setDuration(240L)
            .setInterpolator(DecelerateInterpolator())
            .withEndAction {
                finish()
                overridePendingTransition(0, 0)
            }
            .start()
    }

    override fun onDestroy() {
        spinAnim?.cancel()
        mainHandler.removeCallbacksAndMessages(null)
        bgExecutor.shutdownNow()
        super.onDestroy()
    }

    private fun extractSharedText(intent: Intent?): String {
        if (intent == null || intent.action != Intent.ACTION_SEND) return ""
        val text = intent.getStringExtra(Intent.EXTRA_TEXT)?.trim().orEmpty()
        val subject = intent.getStringExtra(Intent.EXTRA_SUBJECT)?.trim().orEmpty()
        return when {
            text.isNotEmpty() && subject.isNotEmpty() && !text.contains(subject) -> "$subject $text"
            text.isNotEmpty() -> text
            else -> subject
        }
    }
}
