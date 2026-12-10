package com.magnet.cinema.standalone;

import android.app.Application;

public class App extends Application {

    @Override
    public void onCreate() {
        super.onCreate();
        CrashLog.install(this);
        try {
            Engine.get(this).ensureStarted();
        } catch (Throwable ignored) {
        }
    }
}