package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.ai.manager.entity.MaidAIChatManager;
import com.github.tartaricacid.touhoulittlemaid.ai.manager.entity.MaidAIChatData;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import team.winefox.local.PrivateChannel;

/** Stop alternate native entry points before a model call or speech synthesis. */
@Mixin(value=MaidAIChatManager.class,remap=false)
abstract class ManagerGuard extends MaidAIChatData {
    protected ManagerGuard(EntityMaid maid){super(maid);}

    @Inject(method={"chat","tts"},at=@At("HEAD"),cancellable=true,require=2)
    private void winefox$beforeNative(CallbackInfo ci) {
        if(PrivateChannel.blocks(this.maid))ci.cancel();
    }
}
