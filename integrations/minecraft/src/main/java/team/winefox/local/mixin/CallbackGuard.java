package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.ai.manager.entity.STTCallback;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import team.winefox.local.PrivateChannel;

@Mixin(value=STTCallback.class,remap=false)
abstract class CallbackGuard {
    @Shadow @Final private EntityMaid maid;

    @Inject(method="onSuccess(Ljava/lang/String;)V",at=@At("HEAD"),cancellable=true)
    private void winefox$stopPublicEcho(String message,CallbackInfo ci) {
        if(PrivateChannel.blocks(maid))ci.cancel();
    }
}
