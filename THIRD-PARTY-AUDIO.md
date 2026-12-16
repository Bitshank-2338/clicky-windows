# Audio engine notices

Only source runs offer **pyrnnoise 0.4.5** for experimental speech denoising. The Windows installer excludes this package, its native library and pretrained model assets.

- Project and API: <https://github.com/pengzhendong/pyrnnoise>
- Wrapper license: <https://github.com/pengzhendong/pyrnnoise/blob/master/LICENSE>
- RNNoise project and BSD-3-Clause source license: <https://github.com/xiph/rnnoise>
- RNNoise pretrained-weight license discussion: <https://github.com/xiph/rnnoise/issues/284>

The RNNoise project has an open request asking for a specific license statement covering distributed pretrained model weights. This is not a prohibition, but the upstream thread had no maintainer clarification when reviewed on 2026-11-13. Recheck the current upstream terms before a public release that redistributes the RNNoise model/native assets.
