package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.entity.ai.brain.task.MaidFollowOwnerTask;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.server.level.ServerLevel;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import team.winefox.local.HuntDriver;

/** Let the assigned maid walk to her target without the follow task teleporting her back mid-path. */
@Mixin(value=MaidFollowOwnerTask.class,remap=false)
abstract class HuntFollow {
    @Inject(method="checkExtraStartConditions(Lnet/minecraft/server/level/ServerLevel;Lcom/github/tartaricacid/touhoulittlemaid/entity/passive/EntityMaid;)Z",
            at=@At("HEAD"),cancellable=true)
    private void winefox$moving(ServerLevel level,EntityMaid maid,CallbackInfoReturnable<Boolean> ci){
        if(HuntDriver.hasPath(maid))ci.setReturnValue(false);
    }
}
