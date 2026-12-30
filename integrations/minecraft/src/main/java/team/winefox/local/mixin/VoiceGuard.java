package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.client.input.STTChatKey;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import team.winefox.local.PrivateChannel;

/** X chooses a nearby maid independently of the screen, before it starts recording. */
@Mixin(value=STTChatKey.class,remap=false)
abstract class VoiceGuard {
    @Inject(method="sttStart",at=@At("HEAD"),cancellable=true)
    private static void winefox$start(EntityMaid maid,CallbackInfo ci) {
        if(PrivateChannel.blocks(maid)){
            ci.cancel();
            PrivateChannel.voiceDisabled();
        }
    }

    @Inject(method="sttStop",at=@At("HEAD"),cancellable=true)
    private static void winefox$stop(EntityMaid maid,CallbackInfo ci) {
        if(PrivateChannel.blocks(maid))ci.cancel();
    }
}
