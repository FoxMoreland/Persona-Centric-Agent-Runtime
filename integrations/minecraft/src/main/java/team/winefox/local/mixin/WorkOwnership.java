package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.api.task.IMaidTask;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import team.winefox.local.MaidWork;

@Mixin(value=EntityMaid.class,remap=false)
abstract class WorkOwnership {
    @Inject(method="setTask",at=@At("HEAD"))
    private void pcar$manual(IMaidTask task,CallbackInfo ci){
        MaidWork.manual((EntityMaid)(Object)this);
    }

    @Inject(method="canAttack(Lnet/minecraft/world/entity/LivingEntity;)Z",at=@At("HEAD"),cancellable=true)
    private void pcar$target(net.minecraft.world.entity.LivingEntity entity,
                             org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable<Boolean> ci){
        if(!MaidWork.mayTarget((EntityMaid)(Object)this,entity))ci.setReturnValue(false);
    }

    @Inject(method="tick",at=@At("HEAD"))
    private void pcar$beforeBrain(CallbackInfo ci){
        MaidWork.early((EntityMaid)(Object)this);
    }
}
