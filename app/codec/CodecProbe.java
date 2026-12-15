import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.os.Build;
import org.json.JSONObject;

/** Query the same default AVC encoder as scrcpy 3.1, without starting capture. */
public final class CodecProbe {
    public static void main(String[] args) throws Exception {
        MediaCodec codec = MediaCodec.createEncoderByType("video/avc");
        MediaCodecInfo info;
        try {
            info = codec.getCodecInfo();
        } finally {
            codec.release();
        }
        MediaCodecInfo.CodecCapabilities caps = info.getCapabilitiesForType("video/avc");
        MediaCodecInfo.VideoCapabilities v = caps.getVideoCapabilities();
        MediaCodecInfo.EncoderCapabilities e = caps.getEncoderCapabilities();
        JSONObject row = new JSONObject();
        row.put("name", info.getName());
        row.put("min", v.getBitrateRange().getLower());
        row.put("max", v.getBitrateRange().getUpper());
        row.put("cbr", e.isBitrateModeSupported(MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_CBR));
        row.put("vbr", e.isBitrateModeSupported(MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR));
        if (Build.VERSION.SDK_INT >= 29) row.put("hardware", info.isHardwareAccelerated());
        JSONObject sizes = new JSONObject();
        for (int[] size : new int[][]{{1280,720},{1920,1080},{720,1280},{1080,1920}}) {
            for (int fps : new int[]{24,30,60}) {
                String key = size[0] + "x" + size[1] + "@" + fps;
                try {
                    sizes.put(key, v.areSizeAndRateSupported(size[0], size[1], fps));
                } catch (RuntimeException ignored) {
                    // Some vendor codecs fail individual size queries.
                }
            }
        }
        row.put("sizes", sizes);
        System.out.println(row);
    }
}
