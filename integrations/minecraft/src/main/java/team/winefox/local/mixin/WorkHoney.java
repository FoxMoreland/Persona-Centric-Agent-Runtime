package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.entity.ai.brain.task.MaidCollectHoneyTask;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.server.level.ServerLevel;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import team.winefox.local.WorkEffects;

@Mixin(value=MaidCollectHoneyTask.class,remap=false)
abstract class WorkHoney {
    @Unique private WorkEffects.Before pcar$prior;
    @Inject(method="start(Lnet/minecraft/server/level/ServerLevel;Lcom/github/tartaricacid/touhoulittlemaid/entity/passive/EntityMaid;J)V",at=@At("HEAD"),cancellable=true)
    private void pcar$check(ServerLevel level,EntityMaid maid,long tick,CallbackInfo ci){
        pcar$prior=null;
        if(!WorkEffects.allow(maid,"honey")){ci.cancel();return;}
        pcar$prior=WorkEffects.before(maid,false);
    }
    @Inject(method="start(Lnet/minecraft/server/level/ServerLevel;Lcom/github/tartaricacid/touhoulittlemaid/entity/passive/EntityMaid;J)V",at=@At("RETURN"))
    private void pcar$observe(ServerLevel level,EntityMaid maid,long tick,CallbackInfo ci){
        WorkEffects.after(maid,pcar$prior,false);pcar$prior=null;
    }
}
