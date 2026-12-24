package org.bilidrop.companion

import android.animation.ValueAnimator
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Shader
import android.util.AttributeSet
import android.view.View
import android.view.animation.AccelerateDecelerateInterpolator
import android.view.animation.LinearInterpolator
import androidx.core.content.ContextCompat

/**
 * Custom progress bar whose shimmer highlight is strictly canvas-clipped
 * INSIDE the filled Sakura segment — never spilling onto the unfilled track.
 */
class ClippedShimmerProgressBar @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0,
) : View(context, attrs, defStyleAttr) {

    private val trackPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val fillPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val shimmerPaint = Paint(Paint.ANTI_ALIAS_FLAG)

    private val trackRect = RectF()
    private val fillRect = RectF()
    private val clipPath = Path()

    private var currentProgress: Float = 0.12f
    private var shimmerPhase: Float = -0.5f
    private var alive: Boolean = true
    private var fillColorOverride: Int? = null

    private var progressAnim: ValueAnimator? = null
    private val shimmerAnim: ValueAnimator = ValueAnimator.ofFloat(-0.6f, 1.6f).apply {
        duration = 1800L
        repeatCount = ValueAnimator.INFINITE
        interpolator = LinearInterpolator()
        addUpdateListener {
            shimmerPhase = it.animatedValue as Float
            if (alive) invalidate()
        }
    }

    init {
        refreshColors()
    }

    fun refreshColors() {
        trackPaint.color = ContextCompat.getColor(context, R.color.surface_3)
        fillPaint.color = fillColorOverride ?: ContextCompat.getColor(context, R.color.accent)
        invalidate()
    }

    fun setProgressSmooth(pct: Int, isAlive: Boolean, finishedColorRes: Int? = null) {
        val target = (pct.coerceIn(0, 100)) / 100f
        alive = isAlive
        fillColorOverride = finishedColorRes?.let { ContextCompat.getColor(context, it) }
        fillPaint.color = fillColorOverride ?: ContextCompat.getColor(context, R.color.accent)

        progressAnim?.cancel()
        progressAnim = ValueAnimator.ofFloat(currentProgress, target).apply {
            duration = 620L
            interpolator = AccelerateDecelerateInterpolator()
            addUpdateListener {
                currentProgress = it.animatedValue as Float
                invalidate()
            }
            start()
        }
        if (alive && !shimmerAnim.isStarted) {
            shimmerAnim.start()
        } else if (!alive && shimmerAnim.isStarted) {
            shimmerAnim.cancel()
        }
        invalidate()
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        if (alive && !shimmerAnim.isStarted) shimmerAnim.start()
    }

    override fun onDetachedFromWindow() {
        super.onDetachedFromWindow()
        progressAnim?.cancel()
        shimmerAnim.cancel()
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0f || h <= 0f) return
        val r = h / 2f

        trackRect.set(0f, 0f, w, h)
        canvas.drawRoundRect(trackRect, r, r, trackPaint)

        val fillW = (w * currentProgress).coerceAtLeast(if (currentProgress > 0f) h else 0f)
        if (fillW <= 0f) return

        fillRect.set(0f, 0f, fillW, h)
        canvas.drawRoundRect(fillRect, r, r, fillPaint)

        if (alive && fillW > h) {
            canvas.save()
            clipPath.reset()
            clipPath.addRoundRect(fillRect, r, r, Path.Direction.CW)
            canvas.clipPath(clipPath)

            val beamW = fillW * 0.48f
            val leftX = fillW * shimmerPhase - beamW * 0.5f
            shimmerPaint.shader = LinearGradient(
                leftX, 0f, leftX + beamW, 0f,
                intArrayOf(Color.TRANSPARENT, Color.argb(112, 255, 255, 255), Color.TRANSPARENT),
                floatArrayOf(0f, 0.5f, 1f),
                Shader.TileMode.CLAMP,
            )
            canvas.drawRect(fillRect, shimmerPaint)
            canvas.restore()
        }
    }
}
