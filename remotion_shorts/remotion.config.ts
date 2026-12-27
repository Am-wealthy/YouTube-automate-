import {Config} from '@remotion/cli/config';

Config.setVideoImageFormat('jpeg');
Config.setOverwriteOutput(true);
Config.setCodec('h264');
Config.setPixelFormat('yuv420p');
Config.setConcurrency(1);
// WebGL-safe renderer for MapLibre GL JS in headless Chromium / GitHub Actions
Config.setChromiumOpenGlRenderer('angle');
