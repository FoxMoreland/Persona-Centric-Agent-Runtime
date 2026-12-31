package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.entity.ai.brain.task.*;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.server.level.ServerLevel;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import team.winefox.local.WorkGoods;

@Mixin(value={MaidMilkTask.class,MaidShearTask.class,MaidFeedAnimalTask.class,MaidFeedOwnerTask.class,MaidExtinguishingTask.class},remap=false)
abstract class WorkGoodsAction {
    @Inject(method="start(Lnet/minecraft/server/level/ServerLevel;Lcom/github/tartaricacid/touhoulittlemaid/entity/passive/EntityMaid;J)V",at=@At("HEAD"),cancellable=true)
    private void pcar$begin(ServerLevel level,EntityMaid m,long tick,CallbackInfo ci){
        if(!WorkGoods.begin(m))ci.cancel();
    }

    @Inject(method="start(Lnet/minecraft/server/level/ServerLevel;Lcom/github/tartaricacid/touhoulittlemaid/entity/passive/EntityMaid;J)V",at=@At("RETURN"))
    private void pcar$end(ServerLevel level,EntityMaid m,long tick,CallbackInfo ci){WorkGoods.finish(m);}
}
