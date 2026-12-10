package org.nexus.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder

/** Keeps the mesh node running while the screen is off, and holds the multicast lock LAN discovery needs. */
class NodeService : Service() {
    private var lock: WifiManager.MulticastLock? = null

    override fun onCreate() {
        super.onCreate()
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("mesh", "Mesh connection", NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val n = Notification.Builder(this, "mesh").setSmallIcon(R.drawable.ic_stat).setContentTitle("NEXUS is connected to the mesh")
            .setContentText("Reports sync with devices in range, even offline.").setContentIntent(open).setOngoing(true).build()
        if (Build.VERSION.SDK_INT >= 29) startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE) else startForeground(1, n)
        lock = (applicationContext.getSystemService(WIFI_SERVICE) as WifiManager).createMulticastLock("nexus-discovery").apply { setReferenceCounted(false); acquire() }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int) = START_STICKY
    override fun onDestroy() { runCatching { lock?.release() }; super.onDestroy() }
    override fun onBind(intent: Intent?): IBinder? = null
}
