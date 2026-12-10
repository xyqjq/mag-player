package com.magnet.cinema.standalone;

import android.app.Application;

public class App extends Application {

    @Override
    public void onCreate() {
        super.onCreate();
        try {
            Engine.get(this).ensureStarted();
        } catch (Throwable ignored) {
        }
    }
}