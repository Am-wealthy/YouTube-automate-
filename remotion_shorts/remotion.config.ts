import {Config} from '@remotion/cli/config';

Config.setVideoImageFormat('jpeg');
Config.setOverwriteOutput(true);
Config.setCodec('h264');
Config.setPixelFormat('yuv420p');
Config.setConcurrency(1);
// CPU-only GitHub Actions WebGL renderer (ANGLE + SwiftShader) for MapLibre GL JS
Config.setChromiumOpenGlRenderer('swangle');
